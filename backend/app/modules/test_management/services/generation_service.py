"""测试点与测试用例生成批次、人工审核与正式入库闭环服务。

与 Agent Runtime 协作边界：
- Agent 仅可向本服务提交测试点草稿或用例草稿，绝不得未经人工审核直接覆盖或写入正式测试资产；
- 批次创建时自动执行重复识别，记录相似的既有资产与相似度；
- 人工支持单条/批量接受、拒绝、修改草稿，审核后显式提交入库，防重复提交并完整记录审计轨迹。
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    CaseGenerationBatch,
    CaseGenerationDraft,
    TestCase,
    TestPoint,
    TestRequirement,
    TestScope,
    TestStrategy,
)
from app.modules.test_management.schemas.generation import (
    BatchCommitOut,
    BatchCommitRequest,
    BatchReviewRequest,
    CaseGenerationBatchCreate,
    CaseGenerationBatchDetailOut,
    CaseGenerationBatchOut,
    CaseGenerationDraftOut,
)
from app.modules.test_management.services.common import text_similarity
from app.modules.test_management.services.generation_commit_service import (
    GenerationCommitService,
    refresh_batch_counters,
)

DUPLICATE_SIMILARITY_THRESHOLD = 0.85


def _validate_batch_references(db: Session, project_id: int, body: CaseGenerationBatchCreate) -> None:
    if body.requirement_id is not None and not db.scalar(
        select(TestRequirement.id).where(
            TestRequirement.id == body.requirement_id,
            TestRequirement.project_id == project_id,
            TestRequirement.deleted_at.is_(None),
        )
    ):
        raise AppError(404, "REQUIREMENT_NOT_FOUND", "来源测试需求不存在")
    if body.scope_id is not None and not db.scalar(
        select(TestScope.id).where(
            TestScope.id == body.scope_id, TestScope.project_id == project_id, TestScope.deleted_at.is_(None)
        )
    ):
        raise AppError(404, "SCOPE_NOT_FOUND", "关联测试范围不存在")
    if body.strategy_id is not None and not db.scalar(
        select(TestStrategy.id).where(
            TestStrategy.id == body.strategy_id,
            TestStrategy.project_id == project_id,
            TestStrategy.deleted_at.is_(None),
        )
    ):
        raise AppError(404, "STRATEGY_NOT_FOUND", "关联测试策略不存在")


def _load_existing_titles(db: Session, project_id: int, target_type: str) -> list[tuple[int, str]]:
    if target_type == "test_case":
        rows = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        ).all()
        return [(c.id, c.title) for c in rows]
    rows = db.scalars(
        select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
    ).all()
    return [(p.id, p.title) for p in rows]


class GenerationService:
    """用例/测试点生成批次、草稿重复识别、审核与入库服务。"""

    @staticmethod
    def _detect_duplicate(
        title: str,
        existing_items: list[tuple[int, str]],
    ) -> tuple[int | None, float]:
        best_id: int | None = None
        best_score = 0.0
        for item_id, item_title in existing_items:
            score = text_similarity(title, item_title)
            if score > best_score:
                best_score = score
                best_id = item_id
        if best_score >= DUPLICATE_SIMILARITY_THRESHOLD:
            return best_id, best_score
        return None, best_score

    @staticmethod
    def _refresh_batch_counters(db: Session, batch: CaseGenerationBatch) -> list[CaseGenerationDraft]:
        return refresh_batch_counters(db, batch)

    @staticmethod
    def list_batches(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        target_type: str | None = None,
        requirement_id: int | None = None,
    ) -> list[CaseGenerationBatchOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(CaseGenerationBatch).where(CaseGenerationBatch.project_id == project_id)
        if target_type:
            stmt = stmt.where(CaseGenerationBatch.target_type == target_type)
        if requirement_id is not None:
            stmt = stmt.where(CaseGenerationBatch.requirement_id == requirement_id)
        rows = db.scalars(stmt.order_by(CaseGenerationBatch.id.desc())).all()
        return [CaseGenerationBatchOut.model_validate(b) for b in rows]

    @staticmethod
    def get_batch_detail(
        db: Session, auth: AuthContext, project_id: int, batch_id: int
    ) -> CaseGenerationBatchDetailOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        batch = db.scalar(
            select(CaseGenerationBatch).where(
                CaseGenerationBatch.id == batch_id, CaseGenerationBatch.project_id == project_id
            )
        )
        if batch is None:
            raise AppError(404, "GENERATION_BATCH_NOT_FOUND", "生成批次不存在")
        drafts = db.scalars(
            select(CaseGenerationDraft)
            .where(CaseGenerationDraft.batch_id == batch.id)
            .order_by(CaseGenerationDraft.id.asc())
        ).all()
        out = CaseGenerationBatchDetailOut.model_validate(batch)
        out.drafts = [CaseGenerationDraftOut.model_validate(d) for d in drafts]
        return out

    @staticmethod
    def create_batch(
        db: Session, auth: AuthContext, project_id: int, body: CaseGenerationBatchCreate
    ) -> CaseGenerationBatchDetailOut:
        """创建测试点或用例生成批次，自动运行重复识别，仅保存为待审草稿。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        _validate_batch_references(db, project_id, body)

        batch = CaseGenerationBatch(
            project_id=project_id,
            requirement_id=body.requirement_id,
            scope_id=body.scope_id,
            strategy_id=body.strategy_id,
            target_type=body.target_type,
            source_type=body.source_type,
            source_summary=body.source_summary,
            knowledge_refs=body.knowledge_refs,
            agent_session_id=body.agent_session_id,
            status="pending_review",
            total_count=len(body.drafts),
            created_by=auth.user_id,
        )
        db.add(batch)
        db.flush()

        existing_pairs = _load_existing_titles(db, project_id, body.target_type)
        created_drafts: list[CaseGenerationDraft] = []
        for item in body.drafts:
            dup_id, sim_score = GenerationService._detect_duplicate(item.title, existing_pairs)
            draft = CaseGenerationDraft(
                batch_id=batch.id,
                project_id=project_id,
                draft_type=body.target_type,
                title=item.title.strip(),
                payload=item.payload,
                review_status="pending",
                duplicate_case_id=dup_id if body.target_type == "test_case" else None,
                duplicate_point_id=dup_id if body.target_type == "test_point" else None,
                similarity_score=sim_score,
            )
            db.add(draft)
            created_drafts.append(draft)

        db.flush()
        record_audit(
            db,
            action="case_generation_batch.create",
            resource_type="case_generation_batch",
            resource_id=batch.id,
            summary=f"创建 {body.target_type} 生成批次（草稿 {len(created_drafts)} 条，待人工审核）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={"requirement_id": body.requirement_id, "source_type": body.source_type},
        )
        db.commit()
        db.refresh(batch)
        out = CaseGenerationBatchDetailOut.model_validate(batch)
        out.drafts = [CaseGenerationDraftOut.model_validate(d) for d in created_drafts]
        return out

    @staticmethod
    def review_drafts(
        db: Session, auth: AuthContext, project_id: int, batch_id: int, body: BatchReviewRequest
    ) -> CaseGenerationBatchDetailOut:
        return GenerationCommitService.review_drafts(db, auth, project_id, batch_id, body)

    @staticmethod
    def commit_batch(
        db: Session, auth: AuthContext, project_id: int, batch_id: int, body: BatchCommitRequest
    ) -> BatchCommitOut:
        return GenerationCommitService.commit_batch(db, auth, project_id, batch_id, body)


__all__ = ["DUPLICATE_SIMILARITY_THRESHOLD", "GenerationCommitService", "GenerationService"]
