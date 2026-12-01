"""生成批次草稿审核与正式入库服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    CaseGenerationBatch,
    CaseGenerationDraft,
    TestCase,
    TestCaseRevision,
    TestPoint,
    TestSuite,
)
from app.modules.test_management.schemas.generation import (
    BatchCommitOut,
    BatchCommitRequest,
    BatchReviewRequest,
    CaseGenerationBatchDetailOut,
    CaseGenerationDraftOut,
)
from app.modules.test_management.services.common import build_case_snapshot


def refresh_batch_counters(db: Session, batch: CaseGenerationBatch) -> list[CaseGenerationDraft]:
    """根据草稿明细刷新生成批次的计数与整体状态。"""
    drafts = list(
        db.scalars(
            select(CaseGenerationDraft)
            .where(CaseGenerationDraft.batch_id == batch.id)
            .order_by(CaseGenerationDraft.id.asc())
        ).all()
    )
    batch.total_count = len(drafts)
    batch.accepted_count = sum(1 for d in drafts if d.review_status in {"accepted", "modified"})
    batch.rejected_count = sum(1 for d in drafts if d.review_status == "rejected")
    batch.committed_count = sum(
        1 for d in drafts if d.committed_case_id is not None or d.committed_point_id is not None
    )
    pending_count = sum(1 for d in drafts if d.review_status == "pending")
    if batch.committed_count > 0 and pending_count == 0:
        batch.status = "completed"
    elif pending_count < batch.total_count:
        batch.status = "partial_reviewed"
    else:
        batch.status = "pending_review"
    db.flush()
    return drafts


def _get_batch_or_404(db: Session, project_id: int, batch_id: int) -> CaseGenerationBatch:
    batch = db.scalar(
        select(CaseGenerationBatch).where(
            CaseGenerationBatch.id == batch_id, CaseGenerationBatch.project_id == project_id
        )
    )
    if batch is None:
        raise AppError(404, "GENERATION_BATCH_NOT_FOUND", "生成批次不存在")
    return batch


def _check_draft_skip_reason(
    draft: CaseGenerationDraft, skip_duplicates: bool
) -> dict[str, Any] | None:
    if draft.committed_case_id is not None or draft.committed_point_id is not None:
        return {"draft_id": draft.id, "reason": "已入库，跳过重复提交"}
    if draft.review_status not in {"accepted", "modified"}:
        return {"draft_id": draft.id, "reason": f"当前审核状态为 {draft.review_status}，未通过审核"}
    if skip_duplicates and (draft.duplicate_case_id is not None or draft.duplicate_point_id is not None):
        return {
            "draft_id": draft.id,
            "reason": "命中重复检测，按策略跳过入库",
            "duplicate_case_id": draft.duplicate_case_id,
            "duplicate_point_id": draft.duplicate_point_id,
        }
    return None


def _commit_test_point_draft(
    db: Session,
    *,
    project_id: int,
    batch: CaseGenerationBatch,
    draft: CaseGenerationDraft,
    payload: dict[str, Any],
    merged_krefs: list[Any],
    user_id: int,
    now: datetime,
) -> int:
    point = TestPoint(
        project_id=project_id,
        requirement_id=payload.get("requirement_id") or batch.requirement_id,
        scope_id=payload.get("scope_id") or batch.scope_id,
        strategy_id=payload.get("strategy_id") or batch.strategy_id,
        generation_batch_id=batch.id,
        title=draft.title,
        description=str(payload.get("description") or ""),
        category=str(payload.get("category") or "functional"),
        priority=str(payload.get("priority") or "P2"),
        review_status="approved",
        tags=list(payload.get("tags") or []),
        knowledge_refs=merged_krefs,
        created_by=user_id,
    )
    db.add(point)
    db.flush()
    draft.committed_point_id = point.id
    draft.committed_at = now
    return point.id


def _commit_test_case_draft(
    db: Session,
    *,
    project_id: int,
    batch: CaseGenerationBatch,
    draft: CaseGenerationDraft,
    payload: dict[str, Any],
    merged_krefs: list[Any],
    default_suite_id: int | None,
    user_id: int,
    now: datetime,
) -> int:
    case = TestCase(
        project_id=project_id,
        suite_id=payload.get("suite_id") or default_suite_id,
        requirement_id=payload.get("requirement_id") or batch.requirement_id,
        scope_id=payload.get("scope_id") or batch.scope_id,
        test_point_id=payload.get("test_point_id"),
        generation_batch_id=batch.id,
        api_definition_id=payload.get("api_definition_id"),
        scenario_id=payload.get("scenario_id"),
        external_id=payload.get("external_id"),
        title=draft.title,
        category=str(payload.get("category") or "functional"),
        case_type=str(payload.get("case_type") or "manual"),
        priority=str(payload.get("priority") or "P2"),
        review_status="approved",
        preconditions=str(payload.get("preconditions") or ""),
        steps=list(payload.get("steps") or []),
        test_data=dict(payload.get("test_data") or {}),
        expected_result=str(payload.get("expected_result") or ""),
        assertions=list(payload.get("assertions") or []),
        tags=list(payload.get("tags") or []),
        knowledge_refs=merged_krefs,
        is_idempotent=bool(payload.get("is_idempotent", True)),
        version=1,
        created_by=user_id,
    )
    db.add(case)
    db.flush()
    db.add(
        TestCaseRevision(
            case_id=case.id,
            version=1,
            snapshot=build_case_snapshot(case),
            changed_by=user_id,
            change_note=f"来自生成批次 #{batch.id} 审核入库",
        )
    )
    draft.committed_case_id = case.id
    draft.committed_at = now
    return case.id


class GenerationCommitService:
    """草稿人工审核与正式资产入库服务。"""

    @staticmethod
    def review_drafts(
        db: Session, auth: AuthContext, project_id: int, batch_id: int, body: BatchReviewRequest
    ) -> CaseGenerationBatchDetailOut:
        """单条或批量审核草稿（接受 / 拒绝 / 修改后接受）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = _get_batch_or_404(db, project_id, batch_id)
        draft_map = {
            d.id: d
            for d in db.scalars(select(CaseGenerationDraft).where(CaseGenerationDraft.batch_id == batch.id)).all()
        }
        now = datetime.now(UTC)
        for act in body.actions:
            draft = draft_map.get(act.draft_id)
            if draft is None:
                raise AppError(404, "GENERATION_DRAFT_NOT_FOUND", f"草稿 #{act.draft_id} 不存在")
            if draft.committed_case_id is not None or draft.committed_point_id is not None:
                raise AppError(409, "DRAFT_ALREADY_COMMITTED", f"草稿 #{act.draft_id} 已正式入库，禁止重复审核")
            if act.decision == "modified":
                if act.title is not None:
                    draft.title = act.title.strip()
                if act.payload is not None:
                    draft.payload = {**(draft.payload or {}), **act.payload}
            draft.review_status = act.decision
            draft.review_comment = act.comment
            draft.reviewed_by = auth.user_id
            draft.reviewed_at = now

        drafts = refresh_batch_counters(db, batch)
        record_audit(
            db,
            action="case_generation_batch.review",
            resource_type="case_generation_batch",
            resource_id=batch.id,
            summary=f"审核生成批次 #{batch.id}：{len(body.actions)} 条草稿",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(batch)
        out = CaseGenerationBatchDetailOut.model_validate(batch)
        out.drafts = [CaseGenerationDraftOut.model_validate(d) for d in drafts]
        return out

    @staticmethod
    def commit_batch(
        db: Session, auth: AuthContext, project_id: int, batch_id: int, body: BatchCommitRequest
    ) -> BatchCommitOut:
        """将已审核通过（accepted/modified）的草稿正式入库为 TestPoint 或 TestCase。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = _get_batch_or_404(db, project_id, batch_id)
        if body.default_suite_id is not None and not db.scalar(
            select(TestSuite.id).where(
                TestSuite.id == body.default_suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "SUITE_NOT_FOUND", "目标测试套件不存在")

        stmt = select(CaseGenerationDraft).where(CaseGenerationDraft.batch_id == batch.id)
        if body.draft_ids:
            stmt = stmt.where(CaseGenerationDraft.id.in_(body.draft_ids))
        drafts = db.scalars(stmt.order_by(CaseGenerationDraft.id.asc())).all()

        now = datetime.now(UTC)
        created_point_ids: list[int] = []
        created_case_ids: list[int] = []
        skipped_details: list[dict[str, Any]] = []

        for draft in drafts:
            skip_info = _check_draft_skip_reason(draft, body.skip_duplicates)
            if skip_info is not None:
                skipped_details.append(skip_info)
                continue
            payload = draft.payload or {}
            merged_krefs = list(batch.knowledge_refs or [])
            if isinstance(payload.get("knowledge_refs"), list):
                merged_krefs.extend(payload["knowledge_refs"])
            if draft.draft_type == "test_point":
                created_point_ids.append(
                    _commit_test_point_draft(
                        db, project_id=project_id, batch=batch, draft=draft,
                        payload=payload, merged_krefs=merged_krefs, user_id=auth.user_id, now=now,
                    )
                )
            else:
                created_case_ids.append(
                    _commit_test_case_draft(
                        db, project_id=project_id, batch=batch, draft=draft,
                        payload=payload, merged_krefs=merged_krefs,
                        default_suite_id=body.default_suite_id, user_id=auth.user_id, now=now,
                    )
                )

        refresh_batch_counters(db, batch)
        committed_total = len(created_point_ids) + len(created_case_ids)
        record_audit(
            db,
            action="case_generation_batch.commit",
            resource_type="case_generation_batch",
            resource_id=batch.id,
            summary=f"生成批次 #{batch.id} 正式入库：新增 {committed_total} 条，跳过 {len(skipped_details)} 条",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={"created_point_ids": created_point_ids, "created_case_ids": created_case_ids},
        )
        db.commit()
        return BatchCommitOut(
            batch_id=batch.id,
            committed_count=committed_total,
            skipped_count=len(skipped_details),
            created_point_ids=created_point_ids,
            created_case_ids=created_case_ids,
            skipped_details=skipped_details,
        )
