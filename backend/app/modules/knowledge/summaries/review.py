"""知识中心摘要人工审核与分页查询服务（K05 原子条件更新与来源可见性过滤）。

职责边界：
- `review_summary`：要求 `tester` 权限，先校验来源可见性，再以原子条件 SQL UPDATE 校验
  `expected_review_revision` 与可审核状态（ready/partial），冲突返回 409 `SUMMARY_REVIEW_CONFLICT`，
  并在同一事务内写入统一审计日志；
- `list_summaries`：要求 `viewer` 权限，通过 `filter_visible_summaries` 过滤已删除源文档及
  包含已删文档的混合聚合摘要，避免任何不可见摘要经查询接口泄漏。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.schemas import (
    KnowledgeSummaryOut,
    SummaryListOut,
    SummaryReviewDecision,
)
from app.modules.knowledge.summaries.visibility import (
    filter_visible_summaries,
    is_summary_source_visible,
)
from app.modules.system.service import record_audit

_REVIEWABLE_STATUSES = frozenset({"ready", "partial"})


def _diagnose_review_rejection(
    db: Session,
    project_id: int,
    summary_id: int,
    expected_review_revision: int,
) -> AppError:
    """在原子条件更新影响 0 行时，读取最新数据库态并返回精确的 404/409 错误。"""
    latest = db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.id == summary_id,
            KnowledgeSummary.project_id == project_id,
        )
    )
    if latest is None:
        return AppError(404, "SUMMARY_NOT_FOUND", f"摘要修订 #{summary_id} 不存在")
    if latest.generation_status not in _REVIEWABLE_STATUSES:
        return AppError(
            409,
            "SUMMARY_NOT_REVIEWABLE",
            f"当前摘要生成状态为 {latest.generation_status}，仅允许对 ready/partial 状态执行审核",
        )
    return AppError(
        409,
        "SUMMARY_REVIEW_CONFLICT",
        f"摘要审核版本已变更为 v{latest.review_revision}（请求期望 v{expected_review_revision}），请刷新后重试",
    )


def _record_review_audit(
    db: Session,
    auth: AuthContext,
    *,
    organization_id: int,
    project_id: int,
    summary_id: int,
    scope_type: str,
    scope_key: str,
    revision_number: int,
    prev_status: str,
    decision: SummaryReviewDecision,
    new_review_revision: int,
) -> None:
    """在审核同一事务内写入统一审计日志。"""
    action_label = "通过" if decision == "approved" else "驳回"
    record_audit(
        db,
        action=f"knowledge.summary.{decision}",
        resource_type="knowledge_summary",
        resource_id=summary_id,
        summary=f"审核{action_label}知识摘要 #{summary_id}（{scope_type}:{scope_key}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=organization_id,
        project_id=project_id,
        detail={
            "summary_id": summary_id,
            "scope_type": scope_type,
            "scope_key": scope_key,
            "revision_number": revision_number,
            "previous_review_status": prev_status,
            "decision": decision,
            "review_revision": new_review_revision,
        },
    )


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
    """对摘要执行人工审核（通过或驳回），采用原子条件 SQL 更新防并发覆盖并同事务写审计。"""
    organization_id, _ = require_project_role(db, auth, project_id, min_role="tester")

    summary = db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.id == summary_id,
            KnowledgeSummary.project_id == project_id,
        )
    )
    if summary is None:
        raise AppError(404, "SUMMARY_NOT_FOUND", f"摘要修订 #{summary_id} 不存在")
    if not is_summary_source_visible(db, summary, project_id):
        raise AppError(
            404,
            "SUMMARY_SOURCE_UNAVAILABLE",
            f"摘要修订 #{summary_id} 关联的源文档或知识库已删除或不可见，无法执行审核",
        )
    if summary.generation_status not in _REVIEWABLE_STATUSES:
        raise AppError(
            409,
            "SUMMARY_NOT_REVIEWABLE",
            f"当前摘要生成状态为 {summary.generation_status}，仅允许对 ready/partial 状态执行审核",
        )

    prev_status, scope_type, scope_key, revision_number = (
        summary.review_status, summary.scope_type, summary.scope_key, summary.revision_number
    )
    now = datetime.now(UTC)
    next_verification = "human_approved" if decision == "approved" else KnowledgeSummary.verification_status
    update_stmt = (
        update(KnowledgeSummary)
        .where(
            KnowledgeSummary.id == summary_id,
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.review_revision == expected_review_revision,
            KnowledgeSummary.generation_status.in_(tuple(_REVIEWABLE_STATUSES)),
        )
        .values(
            review_status=decision,
            verification_status=next_verification,
            reviewed_by=auth.user_id,
            reviewed_at=now,
            review_comment=comment.strip()[:1000],
            review_revision=KnowledgeSummary.review_revision + 1,
            updated_at=now,
        )
        .returning(KnowledgeSummary.id)
    )
    if db.scalar(update_stmt) is None:
        db.expire_all()
        raise _diagnose_review_rejection(db, project_id, summary_id, expected_review_revision)

    _record_review_audit(
        db, auth, organization_id=organization_id, project_id=project_id, summary_id=summary_id,
        scope_type=scope_type, scope_key=scope_key, revision_number=revision_number,
        prev_status=prev_status, decision=decision, new_review_revision=expected_review_revision + 1,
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
    """分页查询项目下来源可见的知识摘要当前修订或历史修订列表。"""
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

    candidate_rows = list(
        db.scalars(stmt.order_by(KnowledgeSummary.updated_at.desc(), KnowledgeSummary.id.desc())).all()
    )
    visible_rows = filter_visible_summaries(db, project_id, candidate_rows)
    total = len(visible_rows)
    start = (safe_page - 1) * safe_size
    page_rows = visible_rows[start : start + safe_size]
    return SummaryListOut(
        items=[KnowledgeSummaryOut.model_validate(row) for row in page_rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )
