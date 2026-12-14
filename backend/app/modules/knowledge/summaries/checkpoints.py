"""摘要任务分片检查点持久化、预算账本落盘与结果安全合并模块（IC01/IC06）。

职责边界：
- 所有持久化均使用独立短事务（`SELECT Job FOR UPDATE` + `ctx.verify_ownership(db)`），严禁在模型调用期间持有数据库连接；
- 统一管理 `Job.result_summary["checkpoints"][str(summary_id)]` 的读写与签名校验；
- 统一管理 `Job.usage_json` 的实时原子落盘，支持重试/续跑从持久态水合预算；
- 保证 `JobExecutionOutcome.result_summary` 与已落盘 `checkpoints` / `continuation` 合并而非覆盖。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext
from app.modules.execution.models import Job
from app.modules.knowledge.summaries.schemas import SummaryPayload


def checkpoint_meta(manifest_hash: str, model_fp: str, prompt_ver: str, schema_ver: int) -> dict[str, Any]:
    """构造检查点强绑定签名元数据（清单哈希 + 模型指纹 + 提示词版本 + Schema 版本）。"""
    return {
        "input_manifest_hash": str(manifest_hash or ""),
        "model_fingerprint": str(model_fp or ""),
        "prompt_version": str(prompt_ver or ""),
        "output_schema_version": int(schema_ver or 1),
    }


def load_valid_checkpoints(
    result_summary: dict[str, Any] | None,
    summary_id: int,
    expected_meta: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """仅当检查点签名元数据完全匹配时返回已落盘分片映射，否则丢弃不复用。"""
    all_cps = result_summary.get("checkpoints") if isinstance(result_summary, dict) else None
    entry = all_cps.get(str(summary_id)) if isinstance(all_cps, dict) else None
    if not isinstance(entry, dict) or entry.get("meta") != expected_meta:
        return {}
    parts = entry.get("partitions")
    return dict(parts) if isinstance(parts, dict) else {}


def extract_checkpoint_payload_map(checkpoints: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """将持久化分片条目解包为编排引擎可消费的 `{unit_key: SummaryPayload_dict}` 映射。"""
    payload_map: dict[str, dict[str, Any]] = {}
    for key, entry in checkpoints.items():
        if not isinstance(entry, dict):
            continue
        raw = entry.get("payload") if isinstance(entry.get("payload"), dict) else entry
        if isinstance(raw, dict) and raw.get("abstract"):
            payload_map[key] = raw
    return payload_map


def try_parse_cached_payload(cached: dict[str, Any] | None) -> SummaryPayload | None:
    """安全反序列化单个分片检查点为 `SummaryPayload`，损坏时返回 None。"""
    if not isinstance(cached, dict):
        return None
    raw = cached.get("payload") if isinstance(cached.get("payload"), dict) else cached
    if not isinstance(raw, dict):
        return None
    try:
        return SummaryPayload.model_validate(raw)
    except Exception:  # noqa: BLE001
        return None


def save_partition_checkpoint(
    ctx: ExecutionContext,
    *,
    summary_id: int,
    meta: dict[str, Any],
    unit_key: str,
    unit_kind: str,
    payload_dict: dict[str, Any],
    usage: dict[str, Any] | None = None,
    progress: int | None = None,
) -> bool:
    """在 `SELECT Job FOR UPDATE` 短事务内持久化单个分片检查点，过期 Worker 静默拦截。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
        if job is None or not ctx.verify_ownership(db):
            return False
        rs = dict(job.result_summary or {})
        all_cps = dict(rs.get("checkpoints") or {})
        entry = dict(all_cps.get(str(summary_id)) or {})
        if entry.get("meta") != meta:
            entry = {"meta": meta, "partitions": {}}
        parts = dict(entry.get("partitions") or {})
        parts[unit_key] = {
            "unit_kind": unit_kind,
            "payload": dict(payload_dict),
            "usage": dict(usage or {}),
            "completed_at": datetime.now(UTC).isoformat(),
        }
        entry["partitions"] = parts
        all_cps[str(summary_id)] = entry
        rs["checkpoints"] = all_cps
        job.result_summary = rs
        db.commit()
    ctx.heartbeat(progress=progress)
    return True


def persist_job_budget_snapshot(ctx: ExecutionContext, budget_snap: dict[str, Any]) -> bool:
    """在独立短事务中将预算账本最新快照原子持久化至 `Job.usage_json`。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
        if job is None or not ctx.verify_ownership(db):
            return False
        job.usage_json = dict(budget_snap)
        db.commit()
        return True


def persist_job_continuation_state(ctx: ExecutionContext, continuation_state: dict[str, Any]) -> bool:
    """在独立短事务中将最新续批状态合并写入 `Job.result_summary["continuation"]`。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
        if job is None or not ctx.verify_ownership(db):
            return False
        rs = dict(job.result_summary or {})
        rs["continuation"] = dict(continuation_state)
        job.result_summary = rs
        db.commit()
        return True


def merge_job_result_summary(job_id: int, updates: dict[str, Any]) -> dict[str, Any]:
    """读取当前 `Job.result_summary` 并合并终态字段，严禁覆盖已落盘的 `checkpoints` 与 `continuation`。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        base = dict(job.result_summary or {}) if job is not None else {}
    for key, val in updates.items():
        if key == "continuation" and isinstance(base.get("continuation"), dict) and isinstance(val, dict):
            base["continuation"] = {**base["continuation"], **val}
        else:
            base[key] = val
    return base


def extract_inheritable_checkpoints(
    parent_result_summary: dict[str, Any] | None,
    old_summary_id: int,
    expected_meta: dict[str, Any],
) -> dict[str, Any] | None:
    """在人工重试时提取与新修订签名完全一致的旧分片检查点，避免重复付费调用。"""
    parts = load_valid_checkpoints(parent_result_summary, old_summary_id, expected_meta)
    if not parts:
        return None
    return {"meta": dict(expected_meta), "partitions": parts}


def carry_forward_checkpoints(
    db: Any,
    parent_job: Job,
    created_rows: list[Any],
    model_fingerprint: str,
) -> dict[str, Any]:
    """为重试任务的新建摘要修订行按 `(scope_type, scope_key)` 继承签名匹配的分片检查点。"""
    from app.modules.knowledge.reader_models import KnowledgeSummary

    old_rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == parent_job.id)).all())
    old_by_scope = {(r.scope_type, r.scope_key): r for r in old_rows}
    inherited: dict[str, Any] = {}
    for row in created_rows:
        old_r = old_by_scope.get((row.scope_type, row.scope_key))
        if old_r is None:
            continue
        meta = checkpoint_meta(row.input_manifest_hash, model_fingerprint, row.prompt_version, row.output_schema_version)
        carried = extract_inheritable_checkpoints(parent_job.result_summary, old_r.id, meta)
        if carried is not None:
            inherited[str(row.id)] = carried
    return inherited
