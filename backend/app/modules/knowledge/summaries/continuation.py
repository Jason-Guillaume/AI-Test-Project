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
from app.modules.execution.models import Job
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


def resolve_parent_continuation(
    db: Session, project_id: int, parent_job_id: int | None, plan: ScopePlan
) -> tuple[Job | None, int | None, str, str, dict[str, Any], dict[str, Any]]:
    """解析父任务续批链上下文并校验全量成员是否漂移。"""
    if parent_job_id is None:
        return None, None, uuid.uuid4().hex[:16], plan.scope_digest, {}, {}
    parent = db.scalar(select(Job).where(Job.id == parent_job_id, Job.project_id == project_id, Job.job_type == "knowledge_summary"))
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
    return parent, root_id, run_id, (frozen_digest or plan.scope_digest), p_cont, dict(parent.usage_json or {})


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
) -> int | None:
    """当 `auto_continue=True` 且允许继续时，提交下一批次持久化任务并返回 `next_job_id`。"""
    if (
        cancelled
        or budget_exhausted
        or not continuation_state.get("auto_continue")
        or not continuation_state.get("continuation_available")
        or continuation_state.get("membership_drifted")
        or continuation_state.get("next_after_document_id") is None
    ):
        return None
    from app.core.deps import AuthContext
    from app.modules.knowledge.summaries.jobs import continue_summary_job
    from app.modules.knowledge.summaries.schemas import SummaryJobContinueRequest

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.cancel_requested:
            return None
        auth = AuthContext(
            user_id=int(job.triggered_by or 0),
            username="summary_auto_continuation",
            is_admin=True,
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
            return next_out.job_id
        except Exception:  # noqa: BLE001
            return None
