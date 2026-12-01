"""测试点与测试用例生成批次、人工审核与正式入库闭环服务。

与 Agent Runtime 协作边界：
- Agent 仅可向本服务提交测试点草稿或用例草稿，绝不得未经人工审核直接覆盖或写入正式测试资产；
- 批次创建时自动执行重复识别，记录相似的既有资产与相似度；
- 人工支持单条/批量接受、拒绝、修改草稿，审核后显式提交入库，防重复提交并完整记录审计轨迹。
"""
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
    TestRequirement,
    TestScope,
    TestStrategy,
    TestSuite,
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
from app.modules.test_management.services.common import build_case_snapshot, text_similarity

DUPLICATE_SIMILARITY_THRESHOLD = 0.85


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

        # 预加载既有正式资产用于重复识别
        if body.target_type == "test_case":
            existing_pairs = [
                (c.id, c.title)
                for c in db.scalars(
                    select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
                ).all()
            ]
        else:
            existing_pairs = [
                (p.id, p.title)
                for p in db.scalars(
                    select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
                ).all()
            ]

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
        """单条或批量审核草稿（接受 / 拒绝 / 修改后接受）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = db.scalar(
            select(CaseGenerationBatch).where(
                CaseGenerationBatch.id == batch_id, CaseGenerationBatch.project_id == project_id
            )
        )
        if batch is None:
            raise AppError(404, "GENERATION_BATCH_NOT_FOUND", "生成批次不存在")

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

        drafts = GenerationService._refresh_batch_counters(db, batch)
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
        """将已审核通过（accepted/modified）的草稿正式入库为 TestPoint 或 TestCase。

        安全与一致性保障：
        1. 未审核通过（pending/rejected）的草稿绝不入库；
        2. 已入库草稿幂等跳过，防止重复提交；
        3. 仅新建正式资产，绝不直接覆盖已有正式用例或测试点；
        4. 自动继承批次的 requirement_id / scope_id / strategy_id / knowledge_refs 实现来源追踪。
        """
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        batch = db.scalar(
            select(CaseGenerationBatch).where(
                CaseGenerationBatch.id == batch_id, CaseGenerationBatch.project_id == project_id
            )
        )
        if batch is None:
            raise AppError(404, "GENERATION_BATCH_NOT_FOUND", "生成批次不存在")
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
            if draft.committed_case_id is not None or draft.committed_point_id is not None:
                skipped_details.append({"draft_id": draft.id, "reason": "已入库，跳过重复提交"})
                continue
            if draft.review_status not in {"accepted", "modified"}:
                skipped_details.append({"draft_id": draft.id, "reason": f"当前审核状态为 {draft.review_status}，未通过审核"})
                continue
            if body.skip_duplicates and (draft.duplicate_case_id is not None or draft.duplicate_point_id is not None):
                skipped_details.append(
                    {
                        "draft_id": draft.id,
                        "reason": "命中重复检测，按策略跳过入库",
                        "duplicate_case_id": draft.duplicate_case_id,
                        "duplicate_point_id": draft.duplicate_point_id,
                    }
                )
                continue

            payload = draft.payload or {}
            merged_krefs = list(batch.knowledge_refs or [])
            if isinstance(payload.get("knowledge_refs"), list):
                merged_krefs.extend(payload["knowledge_refs"])

            if draft.draft_type == "test_point":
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
                    created_by=auth.user_id,
                )
                db.add(point)
                db.flush()
                draft.committed_point_id = point.id
                draft.committed_at = now
                created_point_ids.append(point.id)
            else:
                case = TestCase(
                    project_id=project_id,
                    suite_id=payload.get("suite_id") or body.default_suite_id,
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
                    created_by=auth.user_id,
                )
                db.add(case)
                db.flush()
                db.add(
                    TestCaseRevision(
                        case_id=case.id,
                        version=1,
                        snapshot=build_case_snapshot(case),
                        changed_by=auth.user_id,
                        change_note=f"来自生成批次 #{batch.id} 审核入库",
                    )
                )
                draft.committed_case_id = case.id
                draft.committed_at = now
                created_case_ids.append(case.id)

        GenerationService._refresh_batch_counters(db, batch)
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
