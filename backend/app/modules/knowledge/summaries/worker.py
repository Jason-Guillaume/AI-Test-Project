"""`knowledge_summary` 后台任务执行器与 CAS 围栏发布模块。

执行严格三段式隔离：
1. Phase 1（短事务）：复核项目与源文档状态 -> 置为 running -> 复制纯内存快照 -> 提交并关闭会话；
2. Phase 2（零 DB 事务）：执行外部模型调用或确定性原文抽取，期间按分片检查取消标记；
3. Phase 3（CAS 短事务）：校验租约所有权、未取消、`job_id` 与实时清单哈希一致后原子切换 `is_current`，
   绝不自动审批（恒为 `review_status="not_reviewed"`）。
"""
from __future__ import annotations

from sqlalchemy import select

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
from app.modules.knowledge.summaries.manifest import (
    TaskSnap,
    build_task_snapshot,
    compute_live_manifest_hash,
)
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMAdapter,
    SummaryModelBinding,
    resolve_effective_summary_model,
)

_CUSTOM_LLM_ADAPTER: SummaryLLMAdapter | None = None


def set_summary_llm_adapter(adapter: SummaryLLMAdapter | None) -> None:
    """设置可选的确定性摘要模型调用适配器（供受控测试注入使用）。"""
    global _CUSTOM_LLM_ADAPTER
    _CUSTOM_LLM_ADAPTER = adapter


def _snapshot_job_inputs(job_id: int) -> tuple[list[TaskSnap], SummaryModelBinding | None, str]:
    """Phase 1：短事务校验权限与源状态、置为 running 并复制纯内存快照，随后立即关闭会话。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return [], None, "摘要任务不存在"
        from app.modules.projects.models import Project

        project = db.get(Project, job.project_id)
        if project is None or project.deleted_at is not None or project.archived_at is not None:
            return [], None, "项目不存在或已归档，终止摘要任务"

        rows = list(
            db.scalars(
                select(KnowledgeSummary)
                .where(KnowledgeSummary.job_id == job_id, KnowledgeSummary.project_id == job.project_id)
                .order_by(KnowledgeSummary.id.asc())
            ).all()
        )
        if not rows:
            return [], None, "未找到关联的排队摘要修订记录"

        payload = job.payload or {}
        kb_id = payload.get("knowledge_base_id")
        kb = db.get(KnowledgeBase, kb_id) if kb_id is not None else None
        binding = resolve_effective_summary_model(
            db,
            int(payload.get("organization_id") or job.organization_id),
            kb=kb,
            override_model_id=payload.get("model_config_id"),
        )
        allow_fallback = bool(payload.get("allow_extractive_fallback", True))

        tasks: list[TaskSnap] = []
        for row in rows:
            live_hash, err = compute_live_manifest_hash(db, row)
            if err or live_hash != row.input_manifest_hash:
                row.generation_status = "stale"
                row.stale_reason = err or "执行前检测到源文档或投影已变更"
                continue
            row.generation_status = "running"
            tasks.append(build_task_snapshot(db, row, allow_fallback))
        db.commit()
        return tasks, binding, ""


def _execute_task_in_memory(
    task: TaskSnap,
    binding: SummaryModelBinding,
    ctx: ExecutionContext,
) -> SummaryRunResult:
    """Phase 2：纯内存与受控外部模型调用（严禁在此阶段打开或持有 DB 事务）。"""
    if ctx.is_cancel_requested():
        return SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消")
    if task.scope_type == "section":
        doc = task.docs[0]
        sec = task.sections_by_doc[doc.id][0]
        return summarize_section(
            sec,
            doc,
            binding,
            llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback,
        )
    if task.scope_type == "document":
        doc = task.docs[0]
        return summarize_document(
            doc,
            task.sections_by_doc.get(doc.id, []),
            binding,
            llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback,
            cancel_check=ctx.is_cancel_requested,
        )

    payloads = list(task.doc_payloads)
    failed_units: list[str] = []
    if not payloads:
        for doc in task.docs:
            if ctx.is_cancel_requested():
                return SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消")
            doc_res = summarize_document(
                doc,
                task.sections_by_doc.get(doc.id, []),
                binding,
                llm_adapter=_CUSTOM_LLM_ADAPTER,
                allow_extractive_fallback=task.allow_extractive_fallback,
                cancel_check=ctx.is_cancel_requested,
            )
            if doc_res.payload is not None and doc_res.status in ("ready", "partial"):
                payloads.append(doc_res.payload)
            else:
                failed_units.append(f"document:{doc.id}")
    else:
        failed_units = list(task.failed_doc_units)
    return summarize_aggregate(
        scope_type=task.scope_type,
        scope_title=task.scope_title,
        doc_payloads=payloads,
        total_documents=len(task.docs),
        failed_units=failed_units,
        binding=binding,
        category=task.category,
        llm_adapter=_CUSTOM_LLM_ADAPTER,
        allow_extractive_fallback=task.allow_extractive_fallback,
    )


def _publish_with_cas(task: TaskSnap, result: SummaryRunResult, ctx: ExecutionContext) -> str:
    """Phase 3：独立短事务执行 CAS 围栏校验并原子切换 is_current，严禁自动审批。"""
    with SessionLocal() as db:
        row = db.get(KnowledgeSummary, task.summary_id)
        if row is None or row.job_id != ctx.job_id:
            return "fenced"
        if not ctx.verify_ownership(db) or ctx.is_cancel_requested() or result.status == "cancelled":
            row.generation_status = "cancelled"
            row.is_current = False
            row.failure_category = "cancelled"
            row.failure_message = "任务已取消或执行租约失效，已拦截发布"
            db.commit()
            return "cancelled"

        live_hash, err = compute_live_manifest_hash(db, row)
        if err or live_hash != task.expected_manifest_hash or row.input_manifest_hash != task.expected_manifest_hash:
            row.generation_status = "stale"
            row.is_current = False
            row.stale_reason = err or "生成期间源文档或阅读投影发生变更，CAS 围栏已拒绝发布"
            db.commit()
            return "stale_fenced"

        if result.status in ("ready", "partial") and result.payload is not None:
            prior = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == row.project_id,
                    KnowledgeSummary.scope_type == row.scope_type,
                    KnowledgeSummary.scope_key == row.scope_key,
                    KnowledgeSummary.is_current.is_(True),
                    KnowledgeSummary.id != row.id,
                )
            )
            if prior is not None:
                prior.is_current = False
                row.supersedes_summary_id = prior.id
            row.is_current = True
            row.generation_status = result.status
            row.review_status = "not_reviewed"
            row.summary_json = result.payload.model_dump(mode="json")
            row.summary_text = result.summary_text
            row.coverage_processed = result.coverage_processed
            row.coverage_total = result.coverage_total
            row.usage_json = result.usage
            db.commit()
            return result.status

        row.is_current = False
        row.generation_status = "failed"
        row.failure_category = result.failure_category or "summary_failed"
        row.failure_message = result.failure_message[:500]
        row.coverage_processed = result.coverage_processed
        row.coverage_total = result.coverage_total
        row.usage_json = result.usage
        db.commit()
        return "failed"


def handle_knowledge_summary_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """`knowledge_summary` 后台任务执行器（短事务读快照 -> 无事务调用模型 -> CAS 发布）。"""
    tasks, binding, err = _snapshot_job_inputs(job_id)
    if err or binding is None:
        return JobExecutionOutcome(status="failed", error_message=err or "摘要模型上下文初始化失败")
    if not tasks:
        return JobExecutionOutcome(status="failed", error_message="任务内全部目标源已变更或失效，未发布摘要")

    outcomes: list[str] = []
    for idx, task in enumerate(tasks, start=1):
        ctx.heartbeat(progress=int((idx - 1) * 100 / max(1, len(tasks))))
        run_res = _execute_task_in_memory(task, binding, ctx)
        published = _publish_with_cas(task, run_res, ctx)
        outcomes.append(published)
        ctx.heartbeat(progress=int(idx * 100 / max(1, len(tasks))))
        if published == "cancelled":
            return JobExecutionOutcome(status="cancelled", error_message="摘要任务已取消")

    published_count = sum(o in ("ready", "partial") for o in outcomes)
    if published_count > 0:
        return JobExecutionOutcome(
            status="succeeded",
            result_summary={"published": published_count, "statuses": outcomes},
        )
    return JobExecutionOutcome(status="failed", error_message=f"摘要生成未通过发布校验：{','.join(outcomes)}")


def register_summary_job_handler() -> None:
    """向全局统一任务调度引擎注册 `knowledge_summary` 执行器。"""
    if not execution_engine.has_handler("knowledge_summary"):
        execution_engine.register_handler("knowledge_summary", handle_knowledge_summary_job)
