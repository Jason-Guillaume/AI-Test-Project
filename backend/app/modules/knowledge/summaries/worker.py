"""`knowledge_summary` 后台任务执行器、分片检查点恢复与围栏原子发布模块（K06）。

三段式隔离：
1. Phase 1（短事务）：校验源状态、跳过已发布修订、装载签名匹配的检查点并构建内存快照；
2. Phase 2（零 DB 事务）：按分片调用模型或原文抽取，每完成一分片独立短事务落盘检查点；
3. Phase 3（围栏短事务）：获取作用域咨询锁，复核租约/取消/可见性/哈希/修订序，原子切换 `is_current`。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.engine import (
    SummaryRunResult,
    summarize_aggregate,
    summarize_document,
    summarize_section,
)
from app.modules.knowledge.summaries.extractor import render_summary_text
from app.modules.knowledge.summaries.manifest import TaskSnap, build_task_snapshot, compute_live_manifest_hash
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMAdapter,
    SummaryModelBinding,
    resolve_effective_summary_model,
)
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.visibility import is_summary_source_visible

_CUSTOM_LLM_ADAPTER: SummaryLLMAdapter | None = None


@dataclass(slots=True)
class _TaskExecutionPlan:
    """单条摘要修订的执行计划与已校验分片检查点。"""

    task: TaskSnap
    prompt_version: str
    output_schema_version: int
    checkpoints: dict[str, dict[str, Any]] = field(default_factory=dict)


def set_summary_llm_adapter(adapter: SummaryLLMAdapter | None) -> None:
    """设置可选的确定性摘要模型调用适配器（供受控测试注入使用）。"""
    global _CUSTOM_LLM_ADAPTER
    _CUSTOM_LLM_ADAPTER = adapter


def acquire_scope_advisory_lock(db: Session, project_id: int, scope_type: str, scope_key: str) -> None:
    """获取作用域级 PostgreSQL 事务咨询锁，串行化修订分配与 `is_current` 原子发布。"""
    digest = hashlib.sha256(f"ksum_scope:{int(project_id)}:{scope_type}:{scope_key}".encode()).digest()[:8]
    lock_id = int.from_bytes(digest, byteorder="big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})


def _merge_usage(acc: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    if not delta:
        return dict(acc)
    return {
        "prompt_tokens": int(acc.get("prompt_tokens", 0)) + int(delta.get("prompt_tokens", 0)),
        "completion_tokens": int(acc.get("completion_tokens", 0)) + int(delta.get("completion_tokens", 0)),
        "total_tokens": int(acc.get("total_tokens", 0)) + int(delta.get("total_tokens", 0)),
        "calls": int(acc.get("calls", 0)) + max(1, int(delta.get("calls", 1))),
        "model_id": delta.get("model_id") or acc.get("model_id", ""),
        "provider": delta.get("provider") or acc.get("provider", ""),
    }


def _cp_meta(manifest_hash: str, model_fp: str, prompt_ver: str, schema_ver: int) -> dict[str, Any]:
    return {
        "input_manifest_hash": manifest_hash, "model_fingerprint": model_fp,
        "prompt_version": prompt_ver, "output_schema_version": int(schema_ver),
    }


def _load_valid_checkpoints(
    result_summary: dict[str, Any] | None, summary_id: int, expected_meta: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """仅当清单哈希、模型指纹、提示词与输出 Schema 版本完全一致时加载分片检查点。"""
    all_cps = result_summary.get("checkpoints") if isinstance(result_summary, dict) else None
    entry = all_cps.get(str(summary_id)) if isinstance(all_cps, dict) else None
    if not isinstance(entry, dict) or entry.get("meta") != expected_meta:
        return {}
    parts = entry.get("partitions")
    return dict(parts) if isinstance(parts, dict) else {}


def _save_partition_checkpoint(
    ctx: ExecutionContext, plan: _TaskExecutionPlan, binding: SummaryModelBinding,
    partition_key: str, payload: SummaryPayload, usage: dict[str, Any],
) -> None:
    """在独立短事务中持久化分片检查点，严禁在模型调用期间持有数据库连接。"""
    meta = _cp_meta(
        plan.task.expected_manifest_hash, binding.fingerprint, plan.prompt_version, plan.output_schema_version
    )
    with SessionLocal() as db:
        if not ctx.verify_ownership(db):
            return
        job = db.get(Job, ctx.job_id)
        if job is None:
            return
        rs, all_cps = dict(job.result_summary or {}), dict((job.result_summary or {}).get("checkpoints") or {})
        entry = dict(all_cps.get(str(plan.task.summary_id)) or {})
        if entry.get("meta") != meta:
            entry = {"meta": meta, "partitions": {}}
        parts = dict(entry.get("partitions") or {})
        parts[partition_key] = {"payload": payload.model_dump(mode="json"), "usage": dict(usage or {})}
        entry["partitions"] = parts
        all_cps[str(plan.task.summary_id)] = entry
        rs["checkpoints"] = all_cps
        job.result_summary = rs
        db.commit()


def _try_parse_cached_payload(cached: dict[str, Any] | None) -> SummaryPayload | None:
    if not isinstance(cached, dict) or not isinstance(cached.get("payload"), dict):
        return None
    try:
        return SummaryPayload.model_validate(cached["payload"])
    except Exception:  # noqa: BLE001
        return None


def _snapshot_job_inputs(job_id: int) -> tuple[list[_TaskExecutionPlan], SummaryModelBinding | None, int, str]:
    """Phase 1：短事务复核源状态、跳过已发布行、装载检查点并构建纯内存快照。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return [], None, 0, "摘要任务不存在"
        from app.modules.projects.models import Project

        project = db.get(Project, job.project_id)
        if project is None or project.deleted_at is not None or project.archived_at is not None:
            return [], None, 0, "项目不存在或已归档，终止摘要任务"

        rows = list(db.scalars(
            select(KnowledgeSummary)
            .where(KnowledgeSummary.job_id == job_id, KnowledgeSummary.project_id == job.project_id)
            .order_by(KnowledgeSummary.id.asc())
        ).all())
        if not rows:
            return [], None, 0, "未找到关联的排队摘要修订记录"

        payload = job.payload or {}
        kb_id = payload.get("knowledge_base_id")
        kb = db.get(KnowledgeBase, kb_id) if kb_id is not None else None
        binding = resolve_effective_summary_model(
            db, int(payload.get("organization_id") or job.organization_id),
            kb=kb, override_model_id=payload.get("model_config_id"),
        )
        allow_fallback = bool(payload.get("allow_extractive_fallback", True))
        plans, already_published = [], 0
        for row in rows:
            if row.is_current or row.generation_status in ("ready", "partial"):
                already_published += 1
                continue
            live_hash, err = compute_live_manifest_hash(db, row)
            if not is_summary_source_visible(db, row, row.project_id) or err or live_hash != row.input_manifest_hash:
                row.generation_status, row.is_current = "stale", False
                row.stale_reason = err or "执行前检测到源文档已删除或阅读投影已变更"
                continue
            row.generation_status = "running"
            meta = _cp_meta(row.input_manifest_hash, binding.fingerprint, row.prompt_version, row.output_schema_version)
            plans.append(_TaskExecutionPlan(
                task=build_task_snapshot(db, row, allow_fallback), prompt_version=row.prompt_version,
                output_schema_version=row.output_schema_version,
                checkpoints=_load_valid_checkpoints(job.result_summary, row.id, meta),
            ))
        db.commit()
        return plans, binding, already_published, ""


def _execute_document_with_checkpoints(
    plan: _TaskExecutionPlan, binding: SummaryModelBinding, ctx: ExecutionContext
) -> SummaryRunResult:
    """按章节分片执行文档摘要，支持从检查点断点续跑而跳过已完成分片。"""
    task = plan.task
    doc = task.docs[0]
    ordered = sorted(task.sections_by_doc.get(doc.id, []), key=lambda s: (int(s.ordinal), int(s.id)))
    total = len(ordered)
    if total == 0:
        return SummaryRunResult(
            status="failed", failure_category="empty_source",
            failure_message="文档缺少活跃的阅读章节投影，请先完成文档解析与投影构建",
        )

    child_payloads: list[SummaryPayload] = []
    failed_units: list[str] = []
    usage_acc: dict[str, Any] = {}
    for idx, sec in enumerate(ordered, start=1):
        if ctx.is_cancel_requested():
            return SummaryRunResult(
                status="cancelled", coverage_processed=len(child_payloads), coverage_total=total,
                failure_category="cancelled", failure_message="任务在分片处理期间被取消", usage=usage_acc,
            )
        part_key = f"section:{sec.section_key or sec.id}"
        cached_payload = _try_parse_cached_payload(plan.checkpoints.get(part_key))
        if cached_payload is not None:
            child_payloads.append(cached_payload)
            usage_acc = _merge_usage(usage_acc, plan.checkpoints[part_key].get("usage") or {})
            continue
        sec_res = summarize_section(
            sec, doc, binding, llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback, id_prefix=f"s{idx}-e",
        )
        usage_acc = _merge_usage(usage_acc, sec_res.usage)
        if sec_res.status == "ready" and sec_res.payload is not None:
            child_payloads.append(sec_res.payload)
            _save_partition_checkpoint(ctx, plan, binding, part_key, sec_res.payload, sec_res.usage)
        else:
            failed_units.append(part_key)

    if not child_payloads:
        return SummaryRunResult(
            status="failed", coverage_total=total, failure_category="all_partitions_failed",
            failure_message="文档全部章节摘要均生成失败", usage=usage_acc,
        )
    if total == 1 and not failed_units:
        only = child_payloads[0]
        return SummaryRunResult(
            status="ready", payload=only, summary_text=render_summary_text(only),
            coverage_processed=1, coverage_total=1, usage=usage_acc,
        )
    agg = summarize_aggregate(
        scope_type="document", scope_title=doc.title, doc_payloads=child_payloads,
        total_documents=total, failed_units=failed_units, binding=binding, category=doc.category,
        llm_adapter=_CUSTOM_LLM_ADAPTER, allow_extractive_fallback=task.allow_extractive_fallback,
    )
    agg.usage = _merge_usage(usage_acc, agg.usage)
    return agg


def _execute_task_in_memory(
    plan: _TaskExecutionPlan, binding: SummaryModelBinding, ctx: ExecutionContext
) -> SummaryRunResult:
    """Phase 2：纯内存与受控外部模型调用（严禁在模型调用期间持有 DB 事务）。"""
    task = plan.task
    if ctx.is_cancel_requested():
        return SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消")
    if task.scope_type == "section":
        doc = task.docs[0]
        return summarize_section(
            task.sections_by_doc[doc.id][0], doc, binding,
            llm_adapter=_CUSTOM_LLM_ADAPTER, allow_extractive_fallback=task.allow_extractive_fallback,
        )
    if task.scope_type == "document":
        return _execute_document_with_checkpoints(plan, binding, ctx)

    payloads = list(task.doc_payloads)
    failed_units = list(task.failed_doc_units) if payloads else []
    if not payloads:
        for doc in task.docs:
            if ctx.is_cancel_requested():
                return SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消")
            part_key = f"document:{doc.id}"
            cached_payload = _try_parse_cached_payload(plan.checkpoints.get(part_key))
            if cached_payload is not None:
                payloads.append(cached_payload)
                continue
            doc_res = summarize_document(
                doc, task.sections_by_doc.get(doc.id, []), binding,
                llm_adapter=_CUSTOM_LLM_ADAPTER, allow_extractive_fallback=task.allow_extractive_fallback,
                cancel_check=ctx.is_cancel_requested,
            )
            if doc_res.payload is not None and doc_res.status in ("ready", "partial"):
                payloads.append(doc_res.payload)
                _save_partition_checkpoint(ctx, plan, binding, part_key, doc_res.payload, doc_res.usage)
            else:
                failed_units.append(part_key)
    return summarize_aggregate(
        scope_type=task.scope_type, scope_title=task.scope_title, doc_payloads=payloads,
        total_documents=len(task.docs), failed_units=failed_units, binding=binding, category=task.category,
        llm_adapter=_CUSTOM_LLM_ADAPTER, allow_extractive_fallback=task.allow_extractive_fallback,
    )


def _check_publish_fence(
    db: Session, row: KnowledgeSummary, result: SummaryRunResult, ctx: ExecutionContext
) -> str | None:
    """在作用域咨询锁内复核执行权、取消状态与任务归属，返回拦截原因或 None。"""
    job = db.get(Job, ctx.job_id)
    if job is None or row.job_id != ctx.job_id:
        return "fenced"
    stale_claim = bool(ctx.claim_token and job.claim_token != ctx.claim_token)
    stale_attempt = bool(ctx.attempt_no and job.attempt_no != ctx.attempt_no)
    if stale_claim or stale_attempt:
        return "fenced"
    if job.cancel_requested or job.status == "cancelled" or ctx.is_cancel_requested() or result.status == "cancelled":
        row.generation_status, row.is_current = "cancelled", False
        row.failure_category, row.failure_message = "cancelled", "任务已取消，围栏已拦截发布"
        db.commit()
        return "cancelled"
    if job.status != "running" or not ctx.verify_ownership(db):
        return "fenced"
    return None


def _publish_with_cas(task: TaskSnap, result: SummaryRunResult, ctx: ExecutionContext) -> str:
    """Phase 3：获取作用域咨询锁并执行围栏校验，单事务原子切换 `is_current`。"""
    with SessionLocal() as db:
        row = db.get(KnowledgeSummary, task.summary_id)
        if row is None or row.job_id != ctx.job_id:
            return "fenced"
        acquire_scope_advisory_lock(db, row.project_id, row.scope_type, row.scope_key)
        db.refresh(row)

        fence_outcome = _check_publish_fence(db, row, result, ctx)
        if fence_outcome is not None:
            return fence_outcome

        live_hash, err = compute_live_manifest_hash(db, row)
        if (
            not is_summary_source_visible(db, row, row.project_id) or err
            or live_hash != task.expected_manifest_hash or row.input_manifest_hash != task.expected_manifest_hash
        ):
            row.generation_status, row.is_current = "stale", False
            row.stale_reason = err or "生成期间源文档已删除或阅读投影发生变更，围栏已拒绝发布"
            db.commit()
            return "stale_fenced"

        if result.status in ("ready", "partial") and result.payload is not None:
            prior = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == row.project_id, KnowledgeSummary.scope_type == row.scope_type,
                    KnowledgeSummary.scope_key == row.scope_key, KnowledgeSummary.is_current.is_(True),
                    KnowledgeSummary.id != row.id,
                )
            )
            if prior is not None and prior.revision_number > row.revision_number:
                row.is_current, row.generation_status = False, "stale"
                row.stale_reason = f"已存在更新修订 v{prior.revision_number}，旧修订 v{row.revision_number} 已拦截"
                db.commit()
                return "superseded_fenced"
            if prior is not None:
                prior.is_current = False
                db.flush()
                row.supersedes_summary_id = prior.id
            row.is_current, row.generation_status = True, result.status
            row.verification_status = result.payload.verification_status or "unverified"
            row.review_status = "not_reviewed"
            row.summary_json, row.summary_text = result.payload.model_dump(mode="json"), result.summary_text
            row.coverage_processed, row.coverage_total = result.coverage_processed, result.coverage_total
            row.usage_json = result.usage
            db.commit()
            return result.status

        row.is_current, row.generation_status = False, "failed"
        row.failure_category = result.failure_category or "summary_failed"
        row.failure_message = result.failure_message[:500]
        row.coverage_processed, row.coverage_total = result.coverage_processed, result.coverage_total
        row.usage_json = result.usage
        db.commit()
        return "failed"


def handle_knowledge_summary_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """`knowledge_summary` 后台任务执行器（短事务读快照 -> 分片检查点生成 -> 围栏发布）。"""
    plans, binding, already_published, err = _snapshot_job_inputs(job_id)
    if err or binding is None:
        return JobExecutionOutcome(status="failed", error_message=err or "摘要模型上下文初始化失败")
    if not plans:
        if already_published > 0:
            return JobExecutionOutcome(
                status="succeeded", result_summary={"published": already_published, "statuses": ["already_published"]}
            )
        return JobExecutionOutcome(status="failed", error_message="任务内全部目标源已变更或失效，未发布摘要")

    outcomes: list[str] = []
    for idx, plan in enumerate(plans, start=1):
        ctx.heartbeat(progress=int((idx - 1) * 100 / max(1, len(plans))))
        published = _publish_with_cas(plan.task, _execute_task_in_memory(plan, binding, ctx), ctx)
        outcomes.append(published)
        ctx.heartbeat(progress=int(idx * 100 / max(1, len(plans))))
        if published == "cancelled":
            return JobExecutionOutcome(status="cancelled", error_message="摘要任务已取消")

    published_count = already_published + sum(o in ("ready", "partial") for o in outcomes)
    if published_count > 0:
        rs = {"published": published_count, "statuses": outcomes}
        return JobExecutionOutcome(status="succeeded", result_summary=rs)
    return JobExecutionOutcome(status="failed", error_message=f"摘要生成未通过发布校验：{','.join(outcomes)}")


def register_summary_job_handler() -> None:
    """向全局统一任务调度引擎注册 `knowledge_summary` 执行器。"""
    if not execution_engine.has_handler("knowledge_summary"):
        execution_engine.register_handler("knowledge_summary", handle_knowledge_summary_job)


# 模块导入时幂等注册执行器，供独立 RQ Worker 直接加载（严禁引入任何 FastAPI 路由）
register_summary_job_handler()
