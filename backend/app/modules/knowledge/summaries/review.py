"""知识中心摘要人工审核与分页查询服务。

职责边界：
- `review_summary`：要求 `tester` 权限，强制校验 `expected_review_revision` 乐观锁（冲突返回 409），
  更新 `review_status`（approved/rejected）并递增 `review_revision`，同时写入统一审计日志；
- `list_summaries`：要求 `viewer` 权限，支持按作用域/文档/章节/状态分页查询当前态与历史修订。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.schemas import (
    KnowledgeSummaryOut,
    SummaryListOut,
    SummaryReviewDecision,
)
from app.modules.system.service import record_audit

_REVIEWABLE_STATUSES = frozenset({"ready", "partial", "stale"})


def review_summary(
    db: Session,
    auth: AuthContext,
    project_id: int,
    summary_id: int,
    *,
    decision: SummaryReviewDecision,
    comment: str = "",
    expected_review_revision: int,
) -> KnowledgeSummary:
    """对摘要执行人工审核（通过或驳回），采用乐观锁防止并发覆盖并记录审计日志。"""
    organization_id, _ = require_project_role(db, auth, project_id, min_role="tester")

    summary = db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.id == summary_id,
            KnowledgeSummary.project_id == project_id,
        )
    )
    if summary is None:
        raise AppError(404, "SUMMARY_NOT_FOUND", f"摘要修订 #{summary_id} 不存在")

    if summary.generation_status not in _REVIEWABLE_STATUSES:
        raise AppError(
            409,
            "SUMMARY_NOT_REVIEWABLE",
            f"当前摘要生成状态为 {summary.generation_status}，仅允许对 ready/partial/stale 状态执行审核",
        )

    if summary.review_revision != expected_review_revision:
        raise AppError(
            409,
            "SUMMARY_REVIEW_CONFLICT",
            f"摘要审核版本已变更为 v{summary.review_revision}（请求期望 v{expected_review_revision}），请刷新后重试",
        )

    prev_status = summary.review_status
    summary.review_status = decision
    summary.reviewed_by = auth.user_id
    summary.reviewed_at = datetime.now(UTC)
    summary.review_comment = comment.strip()[:1000]
    summary.review_revision = summary.review_revision + 1

    action_label = "通过" if decision == "approved" else "驳回"
    record_audit(
        db,
        action=f"knowledge.summary.{decision}",
        resource_type="knowledge_summary",
        resource_id=summary.id,
        summary=f"审核{action_label}知识摘要 #{summary.id}（{summary.scope_type}:{summary.scope_key}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=organization_id,
        project_id=project_id,
        detail={
            "summary_id": summary.id,
            "scope_type": summary.scope_type,
            "scope_key": summary.scope_key,
            "revision_number": summary.revision_number,
            "previous_review_status": prev_status,
            "decision": decision,
            "review_revision": summary.review_revision,
        },
    )
    db.commit()
    db.refresh(summary)
    return summary


def list_summaries(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    scope_type: str | None = None,
    scope_key: str | None = None,
    knowledge_base_id: int | None = None,
    document_id: int | None = None,
    section_id: int | None = None,
    generation_status: str | None = None,
    review_status: str | None = None,
    current_only: bool = True,
    page: int = 1,
    page_size: int = 20,
) -> SummaryListOut:
    """分页查询项目下知识摘要的当前修订或历史修订列表。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    safe_page = max(1, int(page))
    safe_size = max(1, min(100, int(page_size)))

    stmt = select(KnowledgeSummary).where(KnowledgeSummary.project_id == project_id)
    if current_only:
        stmt = stmt.where(KnowledgeSummary.is_current.is_(True))
    if scope_type:
        stmt = stmt.where(KnowledgeSummary.scope_type == scope_type)
    if scope_key:
        stmt = stmt.where(KnowledgeSummary.scope_key == scope_key)
    if knowledge_base_id is not None:
        stmt = stmt.where(KnowledgeSummary.knowledge_base_id == knowledge_base_id)
    if document_id is not None:
        stmt = stmt.where(KnowledgeSummary.document_id == document_id)
    if section_id is not None:
        stmt = stmt.where(KnowledgeSummary.section_id == section_id)
    if generation_status:
        stmt = stmt.where(KnowledgeSummary.generation_status == generation_status)
    if review_status:
        stmt = stmt.where(KnowledgeSummary.review_status == review_status)

    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(
        stmt.order_by(KnowledgeSummary.updated_at.desc(), KnowledgeSummary.id.desc())
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
    ).all()
    return SummaryListOut(
        items=[KnowledgeSummaryOut.model_validate(row) for row in rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )
