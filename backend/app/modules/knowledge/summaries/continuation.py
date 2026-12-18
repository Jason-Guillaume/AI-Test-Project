"""摘要多批次受控续跑状态、幂等游标去重与自动续批衔接模块（IC03）。

职责边界：
- 构造与更新符合契约的 `ContinuationState`（稳定 `root_job_id`、冻结 `frozen_manifest_digest`、确定性 `document_id ASC` 游标）；
- 同一 `(root_job_id, after_document_id)` 重复续跑严格幂等返回已存在任务；
- 在 `auto_continue=True` 且未取消、未耗尽预算、未发生源成员漂移时，于当前批次提交后通过 `execution_engine` 入队下一批次（严禁在单个 Worker 内无界循环）。
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job
from app.modules.knowledge.summaries.budget import SummaryBudgetLedger, SummaryBudgetPolicy
from app.modules.knowledge.summaries.checkpoints import select_authoritative_budget_snapshot
from app.modules.knowledge.summaries.manifest import ScopePlan


def build_continuation_state(
    *,
    run_id: str,
    root_job_id: int | None,
    parent_job_id: int | None,
    scope_key: str,
    frozen_manifest_digest: str,
    plan: ScopePlan,
    auto_continue: bool = False,
    next_job_id: int | None = None,
    completed_doc_ids: list[int] | None = None,
    failed_doc_ids: list[int] | None = None,
    partial_doc_ids: list[int] | None = None,
    membership_drifted: bool = False,
) -> dict[str, Any]:
    """构造标准化的多批次续跑状态字典（供 `Job.payload` / `Job.result_summary` / `SummaryJobOut` 共享）。"""
    comp = sorted({int(i) for i in (completed_doc_ids or [])})
    fail = sorted({int(i) for i in (failed_doc_ids or []) if int(i) not in comp})
    part = sorted({int(i) for i in (partial_doc_ids or []) if int(i) not in comp and int(i) not in fail})
    processed_docs = max(len(comp) + len(part), plan.processed_before_batch + plan.selected_count)
    processed_docs = min(processed_docs, plan.total_authorized)
    return {
        "run_id": run_id,
        "root_job_id": root_job_id,
        "parent_job_id": parent_job_id,
        "next_job_id": next_job_id,
        "scope_key": scope_key,
        "frozen_manifest_digest": frozen_manifest_digest,
        "batch_index": plan.batch_index,
        "total_batches": plan.total_batches,
        "batch_size": plan.batch_size,
        "after_document_id": plan.after_document_id,
        "next_after_document_id": plan.next_after_document_id,
        "total_authorized": plan.total_authorized,
        "processed_documents": processed_docs,
        "completed_doc_ids": comp,
        "failed_doc_ids": fail,
        "partial_doc_ids": part,
        "remaining_count": plan.remaining_count,
        "continuation_available": bool(plan.continuation_available and not membership_drifted),
        "auto_continue": bool(auto_continue),
        "membership_drifted": bool(membership_drifted),
    }


def build_continuation_idempotency_key(root_job_id: int, after_document_id: int) -> str:
    """构造 `(root_job_id, after_document_id)` 确定性续跑幂等键。"""
    return f"ksum-cont:{int(root_job_id)}:after:{int(after_document_id)}"[:120]


def find_existing_continuation_job(
    db: Session,
    *,
    project_id: int,
    root_job_id: int,
    after_document_id: int,
) -> Job | None:
    """查询相同 `(root_job_id, after_document_id)` 是否已存在续跑任务，实现严格幂等。"""
    idem_key = build_continuation_idempotency_key(root_job_id, after_document_id)
    by_key = db.scalar(
        select(Job).where(
            Job.project_id == project_id,
            Job.job_type == "knowledge_summary",
            Job.idempotency_key == idem_key,
        )
    )
    if by_key is not None:
        return by_key
    candidates = list(
        db.scalars(
            select(Job)
            .where(
                Job.project_id == project_id,
                Job.job_type == "knowledge_summary",
                Job.root_job_id == root_job_id,
            )
            .order_by(Job.id.asc())
        ).all()
    )
    for job in candidates:
        cont = (job.payload or {}).get("continuation") or {}
        if cont.get("after_document_id") == int(after_document_id):
            return job
    return None


def extract_job_continuation_state(job: Job) -> dict[str, Any]:
    """从任务结果或载荷中提取最新的续跑状态视图（结果优先，载荷兜底）。"""
    rs_cont = (job.result_summary or {}).get("continuation")
    pl_cont = (job.payload or {}).get("continuation")
    if isinstance(rs_cont, dict) and rs_cont:
        return dict(rs_cont)
    if isinstance(pl_cont, dict) and pl_cont:
        return dict(pl_cont)
    return {}


def update_continuation_after_batch(
    base_cont: dict[str, Any],
    *,
    completed_doc_ids: list[int],
    partial_doc_ids: list[int],
    failed_doc_ids: list[int],
    membership_drifted: bool = False,
    budget_exhausted: bool = False,
    next_job_id: int | None = None,
) -> dict[str, Any]:
    """合并本批次执行结果到续跑状态，确保 disjoint 文档计数与剩余量准确。"""
    merged = dict(base_cont or {})
    prev_comp = set(int(i) for i in (merged.get("completed_doc_ids") or []))
    prev_part = set(int(i) for i in (merged.get("partial_doc_ids") or []))
    prev_fail = set(int(i) for i in (merged.get("failed_doc_ids") or []))

    new_comp = prev_comp | {int(i) for i in completed_doc_ids}
    new_part = (prev_part | {int(i) for i in partial_doc_ids}) - new_comp
    new_fail = (prev_fail | {int(i) for i in failed_doc_ids}) - new_comp - new_part

    total_auth = int(merged.get("total_authorized") or 0)
    next_after = merged.get("next_after_document_id")
    rem = int(merged.get("remaining_count") or 0)
    drifted = bool(merged.get("membership_drifted", False) or membership_drifted)

    merged["completed_doc_ids"] = sorted(new_comp)
    merged["partial_doc_ids"] = sorted(new_part)
    merged["failed_doc_ids"] = sorted(new_fail)
    merged["processed_documents"] = min(total_auth, len(new_comp) + len(new_part)) if total_auth else (len(new_comp) + len(new_part))
    merged["membership_drifted"] = drifted
    merged["continuation_available"] = bool(rem > 0 and next_after is not None and not drifted)
    if next_job_id is not None:
        merged["next_job_id"] = int(next_job_id)
    if budget_exhausted:
        merged["budget_exhausted"] = True
    return merged


def extract_inherited_budget_policy_dict(root_job: Job | None, source_job: Job | None) -> dict[str, Any] | None:
    """从根任务（或父/来源任务）提取冻结的预算策略字典。"""
    for candidate in (root_job, source_job):
        if candidate is None:
            continue
        raw = (candidate.effective_config_json or {}).get("budget_policy")
        if isinstance(raw, dict) and raw:
            return dict(raw)
    return None


def _is_cumulative_budget_exhausted(policy: SummaryBudgetPolicy, auth_usage: dict[str, Any]) -> bool:
    """结合 F01 未结清在途预留折算结果，判定根任务累计预算是否已耗尽。"""
    if not auth_usage:
        return False
    if bool(auth_usage.get("budget_exceeded")):
        return True
    probe = SummaryBudgetLedger.from_snapshot(policy, auth_usage)
    snap = probe.snapshot()
    if (
        snap["calls"] >= policy.max_calls
        or snap["input_tokens"] >= policy.max_input_tokens
        or snap["output_tokens"] >= policy.max_output_tokens
        or snap["total_tokens"] >= policy.max_total_tokens
        or probe.remaining_wall_clock_seconds() <= 0.0
    ):
        return True
    if policy.max_cost_usd is not None and policy.pricing_known:
        est_cost = snap.get("estimated_cost_usd")
        if est_cost is not None and float(est_cost) >= policy.max_cost_usd:
            return True
    return False


def _validate_continuation_rules(
    db: Session,
    project_id: int,
    parent: Job,
    root_job: Job,
    *,
    after_document_id: int | None,
    internal_continuation: bool,
    budget_override: dict[str, Any] | None,
) -> None:
    """校验父任务终态、同根无并发兄弟、游标匹配及根任务累计预算未耗尽。"""
    if not internal_continuation:
        if parent.status not in TERMINAL_JOB_STATUSES:
            raise AppError(409, "PARENT_JOB_NOT_FINISHED", f"父摘要任务 #{parent.id} 尚未执行完成（当前状态：{parent.status}），无法续跑")
        if parent.status != "succeeded":
            raise AppError(409, "PARENT_JOB_NOT_CONTINUABLE", f"父摘要任务 #{parent.id} 状态为 {parent.status}，不允许续跑")
    elif parent.status not in ("running", "succeeded"):
        raise AppError(409, "PARENT_JOB_NOT_CONTINUABLE", f"父摘要任务 #{parent.id} 状态为 {parent.status}，不允许自动续跑")

    sibling_stmt = select(Job.id).where(
        Job.project_id == project_id,
        Job.job_type == "knowledge_summary",
        (Job.root_job_id == root_job.id) | (Job.id == root_job.id),
        Job.status.notin_(TERMINAL_JOB_STATUSES),
    )
    if internal_continuation:
        sibling_stmt = sibling_stmt.where(Job.id != parent.id)
    if db.scalar(sibling_stmt.limit(1)) is not None:
        raise AppError(409, "CONTINUATION_IN_PROGRESS", f"根任务 #{root_job.id} 下已有进行中的续跑批次，禁止并发续跑")

    p_cont = extract_job_continuation_state(parent)
    expected_after = p_cont.get("next_after_document_id")
    if expected_after is None or int(p_cont.get("remaining_count") or 0) <= 0:
        raise AppError(409, "CONTINUATION_NOT_AVAILABLE", "该摘要任务不存在可继续执行的剩余批次")
    if after_document_id is None or int(after_document_id) != int(expected_after):
        raise AppError(409, "CONTINUATION_CURSOR_MISMATCH", f"续跑游标不匹配：期望 after_document_id={expected_after}，实际收到 {after_document_id}")

    if budget_override:
        raise AppError(409, "BUDGET_OVERRIDE_NOT_ALLOWED", "续跑任务不支持通过 budget_override 放宽或修改冻结根预算，请调整知识库预算后发起新任务")
    policy_dict = extract_inherited_budget_policy_dict(root_job, parent)
    if policy_dict is not None:
        auth_usage = select_authoritative_budget_snapshot(root_job.usage_json, parent.usage_json)
        if _is_cumulative_budget_exhausted(SummaryBudgetPolicy.from_dict(policy_dict), auth_usage):
            raise AppError(409, "BUDGET_EXHAUSTED", "根任务累计预算已耗尽，无法继续续跑")


def validate_and_lock_continuation(
    db: Session,
    project_id: int,
    parent_job_id: int,
    *,
    after_document_id: int | None,
    internal_continuation: bool = False,
    budget_override: dict[str, Any] | None = None,
) -> tuple[Job, Job, Job | None]:
    """锁定根任务与父任务，优先执行幂等命中检查，再校验续跑资格与累计预算（F02/F05）。"""
    parent_ref = db.scalar(
        select(Job).where(Job.id == parent_job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary")
    )
    if parent_ref is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"父摘要任务 #{parent_job_id} 不存在")
    root_id = int(parent_ref.root_job_id or parent_ref.id)
    lock_ids = sorted({root_id, int(parent_ref.id)})
    locked = list(db.scalars(select(Job).where(Job.id.in_(lock_ids)).order_by(Job.id.asc()).with_for_update()).all())
    by_id = {j.id: j for j in locked}
    parent, root_job = by_id.get(parent_ref.id), by_id.get(root_id)
    if parent is None or root_job is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"父摘要任务 #{parent_job_id} 或根任务 #{root_id} 不存在")

    if after_document_id is not None:
        existing = find_existing_continuation_job(
            db, project_id=project_id, root_job_id=root_id, after_document_id=int(after_document_id)
        )
        if existing is not None:
            return parent, root_job, existing

    _validate_continuation_rules(
        db, project_id, parent, root_job,
        after_document_id=after_document_id,
        internal_continuation=internal_continuation,
        budget_override=budget_override,
    )
    return parent, root_job, None


def resolve_parent_continuation(
    db: Session, project_id: int, parent_job_id: int | None, plan: ScopePlan, *,
    parent_job: Job | None = None, root_job: Job | None = None,
) -> tuple[Job | None, int | None, str, str, dict[str, Any], dict[str, Any]]:
    """解析父任务续批链上下文并校验全量成员是否漂移。"""
    if parent_job_id is None:
        return None, None, uuid.uuid4().hex[:16], plan.scope_digest, {}, {}
    parent = parent_job or db.scalar(select(Job).where(Job.id == parent_job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
    if parent is None:
        raise AppError(404, "SUMMARY_JOB_NOT_FOUND", f"父摘要任务 #{parent_job_id} 不存在")
    root_id = int(parent.root_job_id or parent.id)
    p_cont = extract_job_continuation_state(parent)
    frozen_digest = str(p_cont.get("frozen_manifest_digest") or (parent.payload or {}).get("frozen_manifest_digest") or "")
    if frozen_digest and plan.scope_digest != frozen_digest:
        raise AppError(
            409, "SCOPE_MEMBERSHIP_DRIFTED", "多批次续跑期间授权成员集合已发生漂移，请重新预览发起新任务",
            details={"frozen_manifest_digest": frozen_digest, "current_scope_digest": plan.scope_digest, "total_authorized": plan.total_authorized},
        )
    run_id = str(p_cont.get("run_id") or uuid.uuid4().hex[:16])
    auth_usage = select_authoritative_budget_snapshot(root_job.usage_json if root_job else None, parent.usage_json)
    return parent, root_id, run_id, (frozen_digest or plan.scope_digest), p_cont, auth_usage


def resolve_submission_chain(
    db: Session, project_id: int, req: Any, plan: ScopePlan, *,
    internal_continuation: bool, budget_override: dict[str, Any] | None, inherit_from_job: Job | None,
) -> tuple[Job | None, Job | None, int | None, str, str, dict[str, Any], dict[str, Any], Job | None]:
    """统一解析提交任务的续跑/重试父根链上下文、累计预算与幂等已存在续跑任务。"""
    if inherit_from_job is not None:
        root_id = int(inherit_from_job.root_job_id or inherit_from_job.id)
        locked_root = db.scalar(select(Job).where(Job.id == root_id).with_for_update())
        active_sibling = db.scalar(
            select(Job).where(
                Job.project_id == project_id, Job.job_type == "knowledge_summary",
                (Job.root_job_id == root_id) | (Job.id == root_id), Job.status.notin_(TERMINAL_JOB_STATUSES),
            ).order_by(Job.id.desc()).limit(1)
        )
        if active_sibling is not None:
            return None, locked_root, root_id, "", "", {}, {}, active_sibling
        usage = select_authoritative_budget_snapshot(locked_root.usage_json if locked_root else None, inherit_from_job.usage_json)
        pol_dict = extract_inherited_budget_policy_dict(locked_root, inherit_from_job)
        if pol_dict is not None and _is_cumulative_budget_exhausted(SummaryBudgetPolicy.from_dict(pol_dict), usage):
            raise AppError(409, "BUDGET_EXHAUSTED", "根任务累计预算已耗尽，无法继续重试")
        parent_job = db.get(Job, inherit_from_job.parent_job_id) if inherit_from_job.parent_job_id else None
        p_cont = extract_job_continuation_state(inherit_from_job)
        run_id = str(p_cont.get("run_id") or uuid.uuid4().hex[:16])
        frozen = str(p_cont.get("frozen_manifest_digest") or (inherit_from_job.payload or {}).get("frozen_manifest_digest") or plan.scope_digest)
        return parent_job, locked_root, root_id, run_id, frozen, p_cont, usage, None
    locked_parent = locked_root = None
    if req.parent_job_id is not None:
        locked_parent, locked_root, existing = validate_and_lock_continuation(
            db, project_id, req.parent_job_id, after_document_id=req.after_document_id,
            internal_continuation=internal_continuation, budget_override=budget_override,
        )
        if existing is not None:
            return locked_parent, locked_root, int(locked_root.id), "", "", {}, {}, existing
    parent_job, root_id, run_id, frozen, p_cont, usage = resolve_parent_continuation(
        db, project_id, req.parent_job_id, plan, parent_job=locked_parent, root_job=locked_root,
    )
    return parent_job, locked_root, root_id, run_id, frozen, p_cont, usage, None


def build_continue_request_payload(
    parent: Job, *, root_id: int, next_after: int, body: Any
) -> dict[str, Any]:
    """根据父任务请求载荷与续跑参数构造下一批次的 `SummaryJobCreateRequest` 字典。"""
    raw_req = dict((parent.payload or {}).get("request") or {})
    raw_req.update({
        "after_document_id": int(next_after), "parent_job_id": parent.id, "auto_continue": bool(body.auto_continue),
        "idempotency_key": build_continuation_idempotency_key(root_id, int(next_after)),
        "expected_manifest_digest": body.expected_manifest_digest,
    })
    if body.max_batch_documents is not None:
        raw_req["max_batch_documents"] = body.max_batch_documents
    if body.allow_extractive_fallback is not None:
        raw_req["allow_extractive_fallback"] = body.allow_extractive_fallback
    return raw_req


def maybe_enqueue_auto_continuation(
    job_id: int,
    continuation_state: dict[str, Any],
    *,
    budget_exhausted: bool,
    cancelled: bool,
) -> tuple[int | None, str | None]:
    """当 `auto_continue=True` 且允许继续时，提交下一批次持久化任务并返回 `(next_job_id, dispatch_error)`。"""
    if (
        cancelled
        or budget_exhausted
        or not continuation_state.get("auto_continue")
        or not continuation_state.get("continuation_available")
        or continuation_state.get("membership_drifted")
        or continuation_state.get("next_after_document_id") is None
    ):
        return None, None
    from app.core.deps import AuthContext
    from app.modules.knowledge.summaries.jobs import continue_summary_job
    from app.modules.knowledge.summaries.schemas import SummaryJobContinueRequest

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.cancel_requested:
            return None, None
        auth = AuthContext(
            user_id=int(job.triggered_by or 0),
            username="summary_auto_continuation",
            is_admin=False,
        )
        try:
            next_out = continue_summary_job(
                db,
                auth,
                job.project_id,
                job_id,
                SummaryJobContinueRequest(auto_continue=True),
                auto_dispatch=True,
                internal_continuation=True,
            )
            return next_out.job_id, None
        except Exception as exc:  # noqa: BLE001
            err = (getattr(exc, "message", None) or str(exc) or exc.__class__.__name__)[:300]
            return None, err
