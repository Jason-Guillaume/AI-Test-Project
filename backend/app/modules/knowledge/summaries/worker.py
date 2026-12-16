"""`knowledge_summary` 后台任务三段式执行器（IC01/IC02/IC03/IC05/IC06）。

职责边界（严禁引入任何 FastAPI 路由，严禁复制编排引擎逻辑）：
1. Phase 1（短事务 `SELECT Job FOR UPDATE`）：校验所有权与自动摘要前置开关、水合预算账本、装载检查点并构建纯内存快照；
2. Phase 2（零 DB 事务）：全作用域统一委托 `engine.py`（共享预算账本、分片/章节检查点、取消感知与心跳）；
3. Phase 3（围栏短事务）：委托 `publication.py` 按全局锁序原子发布，合并而非覆盖 `result_summary`，按需触发受控续批。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries import checkpoints as _cp
from app.modules.knowledge.summaries import continuation as _cont
from app.modules.knowledge.summaries import engine as _eng
from app.modules.knowledge.summaries import model_binding as _mb
from app.modules.knowledge.summaries.budget import (
    SummaryBudgetLedger,
    SummaryBudgetPersistenceError,
    SummaryBudgetPolicy,
)
from app.modules.knowledge.summaries.manifest import TaskSnap, build_task_snapshot, compute_live_manifest_hash
from app.modules.knowledge.summaries.publication import publish_summary_revision
from app.modules.knowledge.summaries.schemas import SummaryPayload
from app.modules.knowledge.summaries.synthesis import ABORT_PERSISTENCE_CATEGORIES, BUDGET_CATEGORIES
from app.modules.knowledge.summaries.visibility import is_summary_source_visible

_CUSTOM_LLM_ADAPTER: _mb.SummaryLLMAdapter | None = None
_publish_with_cas = publish_summary_revision  # 向后兼容别名


@dataclass(slots=True)
class _TaskExecutionPlan:
    """单条摘要修订的执行计划与已校验检查点。"""

    task: TaskSnap
    prompt_version: str
    output_schema_version: int
    cp_meta: dict[str, Any] = field(default_factory=dict)
    checkpoints: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(slots=True)
class _SnapshotOutcome:
    """Phase 1 短事务快照装载结果。"""

    plans: list[_TaskExecutionPlan] = field(default_factory=list)
    binding: _mb.SummaryModelBinding | None = None
    ledger: SummaryBudgetLedger | None = None
    continuation: dict[str, Any] = field(default_factory=dict)
    root_job_id: int = 0
    already_published: int = 0
    fenced: bool = False
    cancelled: bool = False
    error_message: str = ""


def set_summary_llm_adapter(adapter: _mb.SummaryLLMAdapter | None) -> None:
    """设置可选的确定性摘要模型调用适配器（供受控测试注入使用）。"""
    global _CUSTOM_LLM_ADAPTER
    _CUSTOM_LLM_ADAPTER = adapter


def _recheck_auto_summary_gate(
    db: Any, job: Job, kb: KnowledgeBase | None, binding: _mb.SummaryModelBinding, rows: list[KnowledgeSummary]
) -> str | None:
    """自动摘要任务执行前二次复核：开关、知识库状态与模型启用状态任一失效即零付费终止。"""
    payload = job.payload or {}
    if payload.get("trigger_source") != "auto_summary":
        return None
    if kb is None or kb.deleted_at is not None or not bool((kb.summary_config_json or {}).get("auto_summarize", False)):
        reason = "知识库已关闭自动摘要或已删除，自动摘要任务已安全终止"
    elif not binding.available:
        reason = binding.unavailable_reason or "摘要对话模型已不可用，自动摘要任务已安全终止"
    else:
        try:
            _mb.verify_binding_active(db, binding, organization_id=int(payload.get("organization_id") or job.organization_id))
            return None
        except Exception as exc:  # noqa: BLE001
            reason = str(exc)
    for row in rows:
        if row.generation_status in ("queued", "running"):
            row.generation_status, row.is_current = "cancelled", False
            row.failure_category, row.failure_message = "auto_summary_disabled", reason[:500]
    db.commit()
    return reason


def _mark_rows_failed(db: Any, rows: list[KnowledgeSummary], category: str, message: str) -> None:
    """将尚未进入终态的关联摘要行统一落盘为 failed，避免 Job 失败而摘要永久停留在 queued。"""
    for row in rows:
        if row.generation_status in ("queued", "running"):
            row.generation_status, row.is_current, row.failure_category, row.failure_message = "failed", False, category, message[:500]
    db.commit()


def _snapshot_job_inputs(job_id: int, ctx: ExecutionContext) -> _SnapshotOutcome:
    """Phase 1：按 id ASC 锁序短事务锁根任务与当前任务、水合累计预算并落盘崩溃折算。"""
    with SessionLocal() as db:
        root_hint = db.scalar(select(Job.root_job_id).where(Job.id == job_id))
        lock_ids = sorted({int(job_id), int(root_hint)}) if root_hint else [int(job_id)]
        locked = list(db.scalars(select(Job).where(Job.id.in_(lock_ids)).order_by(Job.id.asc()).with_for_update()).all())
        by_id = {j.id: j for j in locked}
        job = by_id.get(job_id)
        if job is None:
            return _SnapshotOutcome(error_message="摘要任务不存在")
        if not ctx.verify_ownership(db):
            return _SnapshotOutcome(fenced=True, error_message="Worker 租约已失效")
        from app.modules.projects.models import Project

        rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id, KnowledgeSummary.project_id == job.project_id).order_by(KnowledgeSummary.id.asc())).all())
        project = db.get(Project, job.project_id)
        if project is None or project.deleted_at is not None or project.archived_at is not None:
            reason = "项目不存在或已归档，终止摘要任务"
            if rows:
                _mark_rows_failed(db, rows, "project_unavailable", reason)
            return _SnapshotOutcome(error_message=reason)
        if not rows:
            return _SnapshotOutcome(error_message="未找到关联的排队摘要修订记录")

        payload = job.payload or {}
        kb_id = payload.get("knowledge_base_id")
        kb = db.get(KnowledgeBase, kb_id) if kb_id is not None else None
        org_id = int(payload.get("organization_id") or job.organization_id)
        try:
            binding = _mb.resolve_effective_summary_model(db, org_id, kb=kb, override_model_id=payload.get("model_config_id"))
        except Exception as exc:  # noqa: BLE001
            _mark_rows_failed(db, rows, "model_unavailable", str(exc) or "摘要对话模型解析失败")
            return _SnapshotOutcome(error_message=str(exc) or "摘要对话模型解析失败")

        auto_err = _recheck_auto_summary_gate(db, job, kb, binding, rows)
        if auto_err is not None:
            return _SnapshotOutcome(cancelled=True, error_message=auto_err)

        root_job_id = int(job.root_job_id or job.id)
        root_job = by_id.get(root_job_id) or job
        frozen_policy = (root_job.effective_config_json or {}).get("budget_policy") or (job.effective_config_json or {}).get("budget_policy")
        if isinstance(frozen_policy, dict) and frozen_policy:
            policy = SummaryBudgetPolicy.from_dict(frozen_policy)
        else:
            pricing = _mb.load_model_pricing(db, binding.model_config_id)
            policy = SummaryBudgetPolicy.from_kb_config(kb.summary_config_json if kb is not None else None, pricing=pricing)
        auth_usage = _cp.select_authoritative_budget_snapshot(root_job.usage_json, job.usage_json)
        ledger = SummaryBudgetLedger.from_snapshot(
            policy, auth_usage or None,
            on_state_change=lambda snap: _cp.persist_job_budget_snapshot(ctx, snap, root_job_id=root_job_id),
        )
        if ledger.had_unresolved_inflight_recovery:
            folded = ledger.snapshot()
            job.usage_json = dict(folded)
            if root_job.id != job.id:
                root_job.usage_json = dict(folded)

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
            meta = _cp.checkpoint_meta(row.input_manifest_hash, binding.fingerprint, row.prompt_version, row.output_schema_version)
            plans.append(_TaskExecutionPlan(
                task=build_task_snapshot(db, row, allow_fallback, root_job_id=root_job_id),
                prompt_version=row.prompt_version, output_schema_version=row.output_schema_version,
                cp_meta=meta, checkpoints=_cp.load_valid_checkpoints(job.result_summary, row.id, meta),
            ))
        cont_state = _cont.extract_job_continuation_state(job)
        db.commit()
        return _SnapshotOutcome(plans=plans, binding=binding, ledger=ledger, continuation=cont_state, root_job_id=root_job_id, already_published=already_published)


def _make_checkpoint_callbacks(
    plan: _TaskExecutionPlan, ctx: ExecutionContext
) -> tuple[dict[str, dict[str, Any]], Any, Any]:
    """构造传给 `engine.py` 的检查点映射与分区/章节持久回调。"""
    cp_payloads = _cp.extract_checkpoint_payload_map(plan.checkpoints)

    def _on_partition_done(part_id: str, payload_dict: dict[str, Any]) -> None:
        cp_payloads[part_id] = payload_dict
        _cp.save_partition_checkpoint(
            ctx, summary_id=plan.task.summary_id, meta=plan.cp_meta,
            unit_key=part_id, unit_kind="section_part", payload_dict=payload_dict,
        )

    def _on_section_done(sec_cp_key: str, payload_dict: dict[str, Any], usage: dict[str, Any]) -> None:
        cp_payloads[sec_cp_key] = payload_dict
        _cp.save_partition_checkpoint(
            ctx, summary_id=plan.task.summary_id, meta=plan.cp_meta, unit_key=sec_cp_key,
            unit_kind="section", payload_dict=payload_dict, usage=usage,
        )
        if plan.task.scope_type == "document" and ":sec:" in sec_cp_key:
            _cp.save_partition_checkpoint(
                ctx, summary_id=plan.task.summary_id, meta=plan.cp_meta,
                unit_key=f"section:{sec_cp_key.rsplit(':', 1)[-1]}", unit_kind="section",
                payload_dict=payload_dict, usage=usage,
            )

    return cp_payloads, _on_partition_done, _on_section_done


def _execute_aggregate_in_memory(
    plan: _TaskExecutionPlan, binding: _mb.SummaryModelBinding, ledger: SummaryBudgetLedger, ctx: ExecutionContext,
    cp_payloads: dict[str, dict[str, Any]], on_part_done: Any, on_sec_done: Any,
) -> tuple[_eng.SummaryRunResult, list[int], list[int], list[int]]:
    """执行 `topic`/`base` 聚合：复用前批与有效文档摘要、仅生成缺失成员并按全量分母综合。"""
    task = plan.task
    doc_payload_map: dict[int, SummaryPayload] = dict(task.reused_doc_payloads)
    completed_ids: list[int] = [did for did, p in doc_payload_map.items() if not p.coverage.is_partial]
    partial_ids: list[int] = [did for did, p in doc_payload_map.items() if p.coverage.is_partial]
    failed_ids: list[int] = []
    failed_units: list[str] = []
    usage_acc: dict[str, Any] = {}
    budget_hit, budget_msg = False, ""

    for idx, doc in enumerate(task.docs):
        if doc.id in doc_payload_map:
            continue
        if ctx.is_cancel_requested():
            return _eng.SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消", usage=usage_acc), completed_ids, partial_ids, failed_ids
        part_key = f"document:{doc.id}"
        cached = _cp.try_parse_cached_payload(plan.checkpoints.get(part_key))
        if cached is not None:
            doc_payload_map[doc.id] = cached
            (partial_ids if cached.coverage.is_partial else completed_ids).append(doc.id)
            usage_acc = _eng.merge_usage(usage_acc, (plan.checkpoints.get(part_key) or {}).get("usage") or {})
            continue
        doc_cp = {k: v for k, v in cp_payloads.items() if k.startswith(f"doc:{doc.id}:") or k.startswith("part:")}
        doc_res = _eng.summarize_document(
            doc, task.sections_by_doc.get(doc.id, []), binding, llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback, cancel_check=ctx.is_cancel_requested,
            checkpoint_map=doc_cp, on_partition_done=on_part_done, on_section_done=on_sec_done,
            budget_ledger=ledger, heartbeat_cb=ctx.heartbeat, require_budget_ledger=True,
        )
        usage_acc = _eng.merge_usage(usage_acc, doc_res.usage)
        if doc_res.status == "cancelled":
            return _eng.SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消", usage=usage_acc), completed_ids, partial_ids, failed_ids
        if doc_res.failure_category in ABORT_PERSISTENCE_CATEGORIES:
            return _eng.SummaryRunResult(status="failed", failure_category=doc_res.failure_category, failure_message=doc_res.failure_message, usage=usage_acc), completed_ids, partial_ids, failed_ids
        if doc_res.payload is not None and doc_res.status in ("ready", "partial"):
            doc_payload_map[doc.id] = doc_res.payload
            (partial_ids if doc_res.status == "partial" else completed_ids).append(doc.id)
            _cp.save_partition_checkpoint(
                ctx, summary_id=task.summary_id, meta=plan.cp_meta, unit_key=part_key,
                unit_kind="document", payload_dict=doc_res.payload.model_dump(mode="json"), usage=doc_res.usage,
            )
            if doc_res.failure_category in BUDGET_CATEGORIES:
                budget_hit, budget_msg = True, doc_res.failure_message
                break
        elif doc_res.failure_category in BUDGET_CATEGORIES:
            budget_hit, budget_msg = True, doc_res.failure_message
            break
        else:
            failed_ids.append(doc.id)
            failed_units.append(part_key)

    ordered_ids = task.all_member_doc_ids or [d.id for d in task.docs]
    ordered_payloads = [doc_payload_map[did] for did in ordered_ids if did in doc_payload_map]
    total_auth = max(int(task.total_authorized or 0), len(ordered_ids), len(ordered_payloads))
    pending_docs = max(int(task.remaining_count or 0), total_auth - len(ordered_payloads) - len(failed_units))
    agg_res = _eng.summarize_aggregate(
        scope_type=task.scope_type, scope_title=task.scope_title, doc_payloads=ordered_payloads,
        total_documents=total_auth, failed_units=failed_units, binding=binding, category=task.category,
        llm_adapter=_CUSTOM_LLM_ADAPTER, allow_extractive_fallback=task.allow_extractive_fallback,
        budget_ledger=ledger, pending_units=pending_docs, usage_acc=usage_acc,
        cancel_check=ctx.is_cancel_requested, require_budget_ledger=True,
        budget_exhausted=budget_hit, budget_msg=budget_msg,
    )
    return agg_res, completed_ids, partial_ids, failed_ids


def _execute_task_in_memory(
    plan: _TaskExecutionPlan, binding: _mb.SummaryModelBinding, ledger: SummaryBudgetLedger, ctx: ExecutionContext
) -> tuple[_eng.SummaryRunResult, list[int], list[int], list[int]]:
    """Phase 2：纯内存与受控模型调用，全作用域统一委托 `engine.py`。"""
    task = plan.task
    if ctx.is_cancel_requested():
        return _eng.SummaryRunResult(status="cancelled", failure_category="cancelled", failure_message="任务已取消"), [], [], []
    cp_payloads, on_part_done, on_sec_done = _make_checkpoint_callbacks(plan, ctx)
    if task.scope_type == "section":
        doc = task.docs[0]
        res = _eng.summarize_section(
            task.sections_by_doc[doc.id][0], doc, binding, llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback, checkpoint_map=cp_payloads,
            on_partition_done=on_part_done, budget_ledger=ledger, cancel_check=ctx.is_cancel_requested,
            heartbeat_cb=ctx.heartbeat, require_budget_ledger=True,
        )
        comp = [doc.id] if res.status == "ready" else []
        part = [doc.id] if res.status == "partial" else []
        fail = [doc.id] if res.status == "failed" else []
        return res, comp, part, fail
    if task.scope_type == "document":
        doc = task.docs[0]
        res = _eng.summarize_document(
            doc, task.sections_by_doc.get(doc.id, []), binding, llm_adapter=_CUSTOM_LLM_ADAPTER,
            allow_extractive_fallback=task.allow_extractive_fallback, cancel_check=ctx.is_cancel_requested,
            checkpoint_map=cp_payloads, on_partition_done=on_part_done, on_section_done=on_sec_done,
            budget_ledger=ledger, heartbeat_cb=ctx.heartbeat, require_budget_ledger=True,
        )
        comp = [doc.id] if res.status == "ready" else []
        part = [doc.id] if res.status == "partial" else []
        fail = [doc.id] if res.status == "failed" else []
        return res, comp, part, fail
    return _execute_aggregate_in_memory(plan, binding, ledger, ctx, cp_payloads, on_part_done, on_sec_done)


def _finalize_batch_continuation(
    job_id: int, ctx: ExecutionContext, snap: _SnapshotOutcome,
    all_comp: list[int], all_part: list[int], all_fail: list[int], outcomes: list[str], budget_exhausted: bool,
) -> dict[str, Any]:
    """合并本批次续跑状态、触发可选自动续批并将派发失败显式落盘（F07）。"""
    cont_state = _cont.update_continuation_after_batch(
        snap.continuation, completed_doc_ids=all_comp, partial_doc_ids=all_part, failed_doc_ids=all_fail,
        membership_drifted=("stale_fenced" in outcomes), budget_exhausted=budget_exhausted,
    )
    if not cont_state:
        return {}
    _cp.persist_job_continuation_state(ctx, cont_state)
    next_job_id, dispatch_err = _cont.maybe_enqueue_auto_continuation(job_id, cont_state, budget_exhausted=budget_exhausted, cancelled=False)
    if next_job_id is not None:
        cont_state["next_job_id"], cont_state["auto_continue_dispatch_failed"] = next_job_id, False
        cont_state.pop("auto_continue_error", None)
        _cp.persist_job_continuation_state(ctx, cont_state)
    elif dispatch_err:
        cont_state["auto_continue_dispatch_failed"], cont_state["auto_continue_error"] = True, dispatch_err[:300]
        cont_state["continuation_available"] = True
        _cp.persist_job_continuation_state(ctx, cont_state)
    return cont_state


def handle_knowledge_summary_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """`knowledge_summary` 后台任务执行器（短事务读快照 -> 统一引擎生成 -> 围栏发布 -> 可选自动续批）。"""
    snap = _snapshot_job_inputs(job_id, ctx)
    if snap.fenced:
        return JobExecutionOutcome(status="failed", error_message=snap.error_message or "Worker 租约已失效")
    if snap.cancelled:
        return JobExecutionOutcome(status="cancelled", error_message=snap.error_message, result_summary=_cp.merge_job_result_summary(job_id, {"statuses": ["cancelled"]}))
    if snap.error_message or snap.binding is None or snap.ledger is None:
        return JobExecutionOutcome(status="failed", error_message=snap.error_message or "摘要模型上下文初始化失败")
    if not snap.plans:
        if snap.already_published > 0:
            return JobExecutionOutcome(status="succeeded", result_summary=_cp.merge_job_result_summary(job_id, {"published": snap.already_published, "statuses": ["already_published"]}))
        return JobExecutionOutcome(status="failed", error_message="任务内全部目标源已变更或失效，未发布摘要")

    outcomes, all_comp, all_part, all_fail, budget_exhausted = [], [], [], [], False
    for idx, plan in enumerate(snap.plans, start=1):
        ctx.heartbeat(progress=int((idx - 1) * 100 / max(1, len(snap.plans))))
        run_res, comp, part, fail = _execute_task_in_memory(plan, snap.binding, snap.ledger, ctx)
        if run_res.failure_category == "ownership_lost":
            return JobExecutionOutcome(status="failed", error_message=run_res.failure_message or "Worker 租约已失效，围栏已安全中止")
        all_comp.extend(comp)
        all_part.extend(part)
        all_fail.extend(fail)
        if run_res.failure_category in BUDGET_CATEGORIES or snap.ledger.snapshot().get("budget_exceeded"):
            budget_exhausted = True
        published = publish_summary_revision(plan.task, run_res, ctx, budget_snapshot=snap.ledger.snapshot(), reused_children=plan.task.reused_children)
        outcomes.append(published)
        if published == "fenced":
            return JobExecutionOutcome(status="failed", error_message="Worker 租约已失效，围栏已安全中止")
        ctx.heartbeat(progress=int(idx * 100 / max(1, len(snap.plans))))
        if published == "cancelled":
            return JobExecutionOutcome(status="cancelled", error_message="摘要任务已取消", result_summary=_cp.merge_job_result_summary(job_id, {"published": snap.already_published, "statuses": outcomes}))

    try:
        _cp.persist_job_budget_snapshot(ctx, snap.ledger.snapshot(), root_job_id=snap.root_job_id)
    except SummaryBudgetPersistenceError as exc:
        if exc.limit_kind == "cancelled":
            return JobExecutionOutcome(status="cancelled", error_message=exc.message, result_summary=_cp.merge_job_result_summary(job_id, {"statuses": outcomes}))
        return JobExecutionOutcome(status="failed", error_message=exc.message)
    cont_state = _finalize_batch_continuation(job_id, ctx, snap, all_comp, all_part, all_fail, outcomes, budget_exhausted)
    published_count = snap.already_published + sum(o in ("ready", "partial") for o in outcomes)
    rs = _cp.merge_job_result_summary(job_id, {
        "published": published_count, "statuses": outcomes, "budget_exhausted": budget_exhausted,
        **({"continuation": cont_state} if cont_state else {}),
    })
    if published_count > 0:
        return JobExecutionOutcome(status="succeeded", result_summary=rs)
    err_prefix = "摘要预算已耗尽（budget_exhausted）" if budget_exhausted else "摘要生成未通过发布校验"
    return JobExecutionOutcome(status="failed", error_message=f"{err_prefix}：{','.join(outcomes)}", result_summary=rs)


def register_summary_job_handler() -> None:
    """向全局统一任务调度引擎注册 `knowledge_summary` 执行器。"""
    if not execution_engine.has_handler("knowledge_summary"):
        execution_engine.register_handler("knowledge_summary", handle_knowledge_summary_job)


# 模块导入时幂等注册执行器，供独立 RQ Worker 直接加载（严禁引入任何 FastAPI 路由）
register_summary_job_handler()
