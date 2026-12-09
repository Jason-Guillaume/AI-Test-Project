"""分片执行逐资产状态账本、确定性结果合并与失败分片孤立重试服务。

核心不变量：
- 维护每个合法资产的唯一状态（pending / running / analyzed / failed / skipped / stale）、源版本与产物 ID；
- 执行前复核资产权限与版本，已删除/已归档/版本漂移资产诚实标为 stale；
- 合并结果严格按分片序号与资产键顺序确定性归并，绝不依赖并发完成顺序，并诚实暴露未完整覆盖；
- 失败分片重试仅重排失败分片与受阻汇总节点，已完成分片及其产物保持原样零重复生成。
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.context_resolver import verify_context_entries
from app.modules.agents.event_store import emit_event
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.models import Job

VALID_ASSET_STATUSES: frozenset[str] = frozenset({"pending", "running", "analyzed", "failed", "skipped", "stale"})
MERGE_NODE_KEY = "scope_merge_summary"


def _load_task_checked(db: Session, auth: AuthContext, project_id: int, task_id: int, *, min_role: str = "viewer") -> SuperAgentTask:
    _, role = require_project_role(db, auth, project_id, min_role=min_role)
    task = db.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task_id, SuperAgentTask.project_id == project_id))
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "协作任务不存在")
    if role != "owner" and not auth.is_admin and task.created_by != auth.user_id:
        raise AppError(404, "TASK_NOT_FOUND", "协作任务不存在")
    return task


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def asset_key(resource_type: str, resource_id: int) -> str:
    """构造稳定资产主键 '{resource_type}:{id}'。"""
    return f"{resource_type}:{resource_id}"


def init_partition_state(manifest: dict[str, Any], partitions: list[dict[str, Any]]) -> dict[str, Any]:
    """初始化分片状态与逐资产追踪账本（所有合法资产均唯一登记，初始状态为 pending）。"""
    ts = _now_iso()
    ledger: dict[str, dict[str, Any]] = {}
    for part in partitions:
        for ref in part["item_refs"]:
            akey = asset_key(ref["resource_type"], int(ref["id"]))
            ledger[akey] = {
                "asset_key": akey,
                "resource_type": ref["resource_type"],
                "id": int(ref["id"]),
                "source_version": ref.get("version"),
                "partition_id": part["partition_id"],
                "worker_node_key": part["worker_node_key"],
                "status": "pending",
                "artifact_id": None,
                "error_reason": "",
                "updated_at": ts,
            }
    return {
        "project_id": int(manifest.get("project_id") or 0),
        "selection_digest": str(manifest.get("selection_digest") or ""),
        "manifest_fingerprint": str(manifest.get("fingerprint") or ""),
        "total_assets": len(ledger),
        "total_partitions": len(partitions),
        "partitions": partitions,
        "asset_ledger": ledger,
        "merge_result": None,
    }


def reconcile_partition_versions(
    db: Session, auth: AuthContext, project_id: int, partition_state: dict[str, Any], worker_node_key: str
) -> dict[str, Any]:
    """分片执行前执行权限与版本复核，将已删除/已归档/版本漂移的资产诚实标为 stale。"""
    part = next((p for p in partition_state.get("partitions") or [] if p.get("worker_node_key") == worker_node_key), None)
    if part is None:
        return {"stale_keys": set(), "valid_count": 0}
    refs = list(part.get("item_refs") or [])
    expected = {asset_key(r["resource_type"], int(r["id"])): r.get("version") for r in refs}
    verified = verify_context_entries(db, auth, project_id, refs, min_role="viewer", expected_revisions=expected)

    ledger = partition_state.get("asset_ledger") or {}
    ts = _now_iso()
    stale_keys: set[str] = set()
    for bad in verified["rejected"]:
        akey = asset_key(str(bad["resource_type"]), int(bad["id"]))
        stale_keys.add(akey)
        if akey in ledger:
            ledger[akey].update({"status": "stale", "error_reason": str(bad.get("reason") or "deleted_or_unauthorized"), "updated_at": ts})
    for dr in verified["stale"]:
        if dr.get("id") is None:
            continue
        akey = asset_key(str(dr["resource_type"]), int(dr["id"]))
        stale_keys.add(akey)
        if akey in ledger:
            ledger[akey].update({"status": "stale", "error_reason": f"version_drift:{dr.get('client_revision')}->{dr.get('server_revision')}", "updated_at": ts})
    return {"stale_keys": stale_keys, "valid_count": len(verified["valid_items"]), "verified": verified}


def mark_partition_running(partition_state: dict[str, Any], worker_node_key: str, *, attempt_no: int = 1) -> None:
    """将指定分片及其未失效资产标记为 running。"""
    part = next((p for p in partition_state.get("partitions") or [] if p.get("worker_node_key") == worker_node_key), None)
    if part is None:
        return
    ts = _now_iso()
    part["status"] = "running"
    part["attempt_no"] = max(int(attempt_no), int(part.get("attempt_no") or 0))
    ledger = partition_state.get("asset_ledger") or {}
    for ref in part.get("item_refs") or []:
        akey = asset_key(ref["resource_type"], int(ref["id"]))
        entry = ledger.get(akey)
        if entry is not None and entry.get("status") in {"pending", "failed"}:
            entry["status"] = "running"
            entry["updated_at"] = ts


def mark_partition_outcome(
    partition_state: dict[str, Any],
    worker_node_key: str,
    *,
    phase: str,
    artifact_id: int | None = None,
    error_reason: str = "",
) -> None:
    """根据 Worker 终态原子更新分片状态与该分片全部资产的唯一终态及产物 ID。"""
    part = next((p for p in partition_state.get("partitions") or [] if p.get("worker_node_key") == worker_node_key), None)
    if part is None:
        return
    ts = _now_iso()
    ledger = partition_state.get("asset_ledger") or {}

    if phase == "completed":
        asset_status, part_status = "analyzed", "completed"
    elif phase in {"cancelled", "blocked_by_dependency"}:
        asset_status, part_status = "skipped", "skipped"
    else:
        asset_status, part_status = "failed", "failed"

    part["status"] = part_status
    if artifact_id is not None:
        part["artifact_id"] = artifact_id
    part["error_reason"] = "" if part_status == "completed" else str(error_reason or "")[:300]

    for ref in part.get("item_refs") or []:
        akey = asset_key(ref["resource_type"], int(ref["id"]))
        entry = ledger.get(akey)
        if entry is None or entry.get("status") == "stale":
            continue
        entry["status"] = asset_status
        if artifact_id is not None and asset_status == "analyzed":
            entry["artifact_id"] = artifact_id
        entry["error_reason"] = "" if asset_status == "analyzed" else str(error_reason or "")[:300]
        entry["updated_at"] = ts


def _summarize_ledger_counts(ledger: dict[str, dict[str, Any]]) -> tuple[dict[str, int], list[dict[str, Any]]]:
    counts = {st: 0 for st in VALID_ASSET_STATUSES}
    uncovered: list[dict[str, Any]] = []
    for akey in sorted(ledger.keys()):
        rec = ledger[akey]
        st = str(rec.get("status") or "pending")
        counts[st if st in counts else "pending"] += 1
        if st != "analyzed":
            uncovered.append({
                "asset_key": akey, "resource_type": rec.get("resource_type"), "id": rec.get("id"),
                "status": st, "partition_id": rec.get("partition_id"),
                "source_version": rec.get("source_version"), "error_reason": rec.get("error_reason") or "",
            })
    return counts, uncovered


def merge_partition_outputs(
    partition_state: dict[str, Any],
    *,
    worker_outputs: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """按确定性分片与资产顺序合并结果，计算真实覆盖率并诚实暴露未完整覆盖。"""
    partitions = sorted(list(partition_state.get("partitions") or []), key=lambda p: int(p.get("index") or 0))
    ledger = partition_state.get("asset_ledger") or {}
    counts, uncovered = _summarize_ledger_counts(ledger)

    total = len(ledger)
    analyzed = counts["analyzed"]
    coverage_ratio = round(analyzed / total, 6) if total > 0 else 1.0
    is_complete = total == analyzed and all(counts[k] == 0 for k in ("failed", "skipped", "stale", "pending", "running"))
    ordered_artifacts: list[int] = []
    ordered_summaries: list[dict[str, Any]] = []
    for part in partitions:
        art_id = part.get("artifact_id")
        if isinstance(art_id, int) and art_id not in ordered_artifacts:
            ordered_artifacts.append(art_id)
        w_out = (worker_outputs or {}).get(part["worker_node_key"]) or {}
        ordered_summaries.append({
            "partition_id": part["partition_id"], "index": part["index"],
            "resource_type": part["resource_type"], "folder_id": part.get("folder_id"),
            "item_count": part["item_count"], "status": part["status"],
            "artifact_id": art_id, "attempt_no": part.get("attempt_no", 0),
            "summary": str(w_out.get("summary") or "")[:240],
        })

    merge_digest = hashlib.sha256(
        json.dumps([(p["partition_id"], p["status"], p["artifact_id"]) for p in ordered_summaries], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    summary_text = (
        f"已完成全部分片确定性合并：覆盖 {analyzed}/{total} 项授权资产（100%）。"
        if is_complete
        else f"未完整覆盖：已分析 {analyzed}/{total} 项（失败 {counts['failed']}、陈旧 {counts['stale']}、跳过 {counts['skipped']}、待处理 {counts['pending'] + counts['running']}），请重试失败分片。"
    )
    merged = {
        "selection_digest": partition_state.get("selection_digest") or "", "merge_digest": merge_digest,
        "total_assets": total, "status_counts": counts, "analyzed_count": analyzed,
        "failed_count": counts["failed"], "skipped_count": counts["skipped"], "stale_count": counts["stale"],
        "pending_count": counts["pending"], "running_count": counts["running"],
        "coverage_ratio": coverage_ratio, "is_complete": is_complete, "incomplete_coverage": not is_complete,
        "uncovered_total": len(uncovered), "uncovered_assets": uncovered[:200],
        "artifact_ids": ordered_artifacts, "partitions": ordered_summaries, "summary": summary_text,
    }
    partition_state["merge_result"] = merged
    return merged


def _reset_failed_partition_worker(
    db: Session,
    *,
    project_id: int,
    task: SuperAgentTask,
    part: dict[str, Any],
    worker: SuperAgentWorkerRun,
    ledger: dict[str, dict[str, Any]],
    ts: str,
) -> None:
    pid = part["partition_id"]
    worker.attempt_no += 1
    worker.status, worker.phase, worker.status_reason, worker.finished_at = "queued", "queued", f"失败分片隔离重试 ({pid})", None
    if worker.job_id and (job := db.get(Job, worker.job_id)):
        job.attempt_no, job.status, job.phase = worker.attempt_no, "queued", "queued"
        job.cancel_requested, job.pause_requested, job.error_message, job.finished_at = False, False, "", None
    part["status"] = "pending"
    part["error_reason"] = ""
    part["attempt_no"] = worker.attempt_no
    for ref in part.get("item_refs") or []:
        akey = asset_key(ref["resource_type"], int(ref["id"]))
        if akey in ledger and ledger[akey].get("status") != "stale":
            ledger[akey].update({"status": "pending", "error_reason": "", "updated_at": ts})
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=task.session_id,
        worker_run_id=worker.id, job_id=worker.job_id, event_family="worker.retrying",
        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "partition_id": pid, "attempt_no": worker.attempt_no, "decision": "partition_retry"},
    )


def retry_failed_partitions(
    db: Session, auth: AuthContext, project_id: int, task_id: int, *, partition_ids: list[str] | None = None
) -> dict[str, Any]:
    """仅重试失败分片并保留全部已完成分片与产物，绝不重复生成成功产物。"""
    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    page_ctx = dict(task.page_context_json or {})
    p_state = page_ctx.get("partition_state")
    if not isinstance(p_state, dict) or not p_state.get("partitions"):
        raise AppError(409, "NO_PARTITION_STATE", "当前任务未启用分片编排状态")

    workers = list(
        db.scalars(
            select(SuperAgentWorkerRun).where(
                SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version
            )
        ).all()
    )
    worker_by_key = {w.node_key: w for w in workers}
    part_by_id = {p["partition_id"]: p for p in p_state["partitions"]}

    requested_ids = list(dict.fromkeys(partition_ids)) if partition_ids else [
        p["partition_id"]
        for p in p_state["partitions"]
        if p.get("status") == "failed" or (worker_by_key.get(p["worker_node_key"]) and worker_by_key[p["worker_node_key"]].phase == "failed")
    ]
    if not requested_ids:
        raise AppError(409, "NO_FAILED_PARTITIONS", "当前任务没有可重试的失败分片")

    preserved_parts = [p["partition_id"] for p in p_state["partitions"] if p.get("status") == "completed"]
    ledger = p_state.get("asset_ledger") or {}
    ts = _now_iso()
    retried_parts: list[str] = []

    for pid in requested_ids:
        part = part_by_id.get(pid)
        if part is None:
            raise AppError(404, "PARTITION_NOT_FOUND", f"分片不存在：{pid}")
        worker = worker_by_key.get(part["worker_node_key"])
        if worker is None:
            raise AppError(404, "WORKER_NOT_FOUND", f"分片对应 Worker 不存在：{part['worker_node_key']}")
        if worker.phase == "completed" or part.get("status") == "completed":
            raise AppError(409, "PARTITION_ALREADY_COMPLETED", f"分片 {pid} 已成功完成，禁止重复执行或覆写产物")
        _reset_failed_partition_worker(db, project_id=project_id, task=task, part=part, worker=worker, ledger=ledger, ts=ts)
        retried_parts.append(pid)

    merge_worker = worker_by_key.get(MERGE_NODE_KEY)
    if merge_worker is not None and merge_worker.phase in {"blocked_by_dependency", "failed", "cancelled"}:
        merge_worker.attempt_no += 1
        merge_worker.status, merge_worker.phase, merge_worker.status_reason, merge_worker.finished_at = "queued", "queued", "等待重跑分片完成后重新合并", None
        if merge_worker.job_id and (mjob := db.get(Job, merge_worker.job_id)):
            mjob.attempt_no, mjob.status, mjob.phase, mjob.finished_at = merge_worker.attempt_no, "queued", "queued", None

    task.phase, task.status = "running", "running"
    task.status_reason = f"隔离重试 {len(retried_parts)} 个失败分片（保留 {len(preserved_parts)} 个成功分片产物）"
    if task.parent_job_id and (pjob := db.get(Job, task.parent_job_id)):
        pjob.phase, pjob.status, pjob.finished_at, pjob.error_message = "running", "running", None, ""

    page_ctx["partition_state"] = p_state
    task.page_context_json = page_ctx
    flag_modified(task, "page_context_json")
    db.commit()
    return {
        "task_id": task.id,
        "retried_partition_ids": retried_parts,
        "preserved_partition_ids": preserved_parts,
        "phase": task.phase,
        "status": task.status,
    }
