"""测试用例管理、版本快照/回滚、复制、批量操作与归档服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.models import ApiDefinition
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestCaseRevision,
    TestPoint,
    TestRequirement,
    TestScope,
    TestSuite,
)
from app.modules.test_management.schemas.cases import (
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseCloneRequest,
    TestCaseCreate,
    TestCaseOut,
    TestCaseReviewRequest,
    TestCaseRevisionOut,
    TestCaseUpdate,
)
from app.modules.test_management.services.common import build_case_snapshot


class CaseService:
    """统一测试用例资产管理服务（手工 / 接口 / UI / 脚本 / 场景）。"""

    @staticmethod
    def _validate_refs(
        db: Session,
        project_id: int,
        *,
        suite_id: int | None = None,
        requirement_id: int | None = None,
        scope_id: int | None = None,
        test_point_id: int | None = None,
        api_definition_id: int | None = None,
        scenario_id: int | None = None,
    ) -> None:
        if suite_id is not None and not db.scalar(
            select(TestSuite.id).where(
                TestSuite.id == suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "SUITE_NOT_FOUND", "关联测试套件不存在")
        if requirement_id is not None and not db.scalar(
            select(TestRequirement.id).where(
                TestRequirement.id == requirement_id,
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "REQUIREMENT_NOT_FOUND", "关联测试需求不存在")
        if scope_id is not None and not db.scalar(
            select(TestScope.id).where(
                TestScope.id == scope_id, TestScope.project_id == project_id, TestScope.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "SCOPE_NOT_FOUND", "关联测试范围不存在")
        if test_point_id is not None and not db.scalar(
            select(TestPoint.id).where(
                TestPoint.id == test_point_id, TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "TEST_POINT_NOT_FOUND", "关联测试点不存在")
        if api_definition_id is not None and not db.scalar(
            select(ApiDefinition.id).where(
                ApiDefinition.id == api_definition_id,
                ApiDefinition.project_id == project_id,
                ApiDefinition.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "API_DEFINITION_NOT_FOUND", "关联接口定义不存在")
        if scenario_id is not None and not db.scalar(
            select(BusinessScenario.id).where(
                BusinessScenario.id == scenario_id,
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "SCENARIO_NOT_FOUND", "关联业务场景不存在")

    @staticmethod
    def list_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        suite_id: int | None = None,
        requirement_id: int | None = None,
        scope_id: int | None = None,
        test_point_id: int | None = None,
        case_type: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        review_status: str | None = None,
        tag: str | None = None,
        keyword: str | None = None,
        include_archived: bool = False,
    ) -> PaginatedResponse[TestCaseOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        if not include_archived:
            stmt = stmt.where(TestCase.archived_at.is_(None))
        if suite_id is not None:
            stmt = stmt.where(TestCase.suite_id == suite_id)
        if requirement_id is not None:
            stmt = stmt.where(TestCase.requirement_id == requirement_id)
        if scope_id is not None:
            stmt = stmt.where(TestCase.scope_id == scope_id)
        if test_point_id is not None:
            stmt = stmt.where(TestCase.test_point_id == test_point_id)
        if case_type:
            stmt = stmt.where(TestCase.case_type == case_type)
        if category:
            stmt = stmt.where(TestCase.category == category)
        if priority:
            stmt = stmt.where(TestCase.priority == priority)
        if review_status:
            stmt = stmt.where(TestCase.review_status == review_status)
        if tag:
            stmt = stmt.where(TestCase.tags.contains([tag]))
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(TestCase.title.ilike(pattern), TestCase.external_id.ilike(pattern)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(TestCase.sort_order.asc(), TestCase.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[TestCaseOut.model_validate(c) for c in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def get_case(db: Session, auth: AuthContext, project_id: int, case_id: int) -> TestCaseOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        return TestCaseOut.model_validate(case)

    @staticmethod
    def create_case(db: Session, auth: AuthContext, project_id: int, body: TestCaseCreate) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        CaseService._validate_refs(
            db,
            project_id,
            suite_id=body.suite_id,
            requirement_id=body.requirement_id,
            scope_id=body.scope_id,
            test_point_id=body.test_point_id,
            api_definition_id=body.api_definition_id,
            scenario_id=body.scenario_id,
        )
        case = TestCase(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        case.title = case.title.strip()
        db.add(case)
        db.flush()
        db.add(
            TestCaseRevision(
                case_id=case.id,
                version=1,
                snapshot=build_case_snapshot(case),
                changed_by=auth.user_id,
                change_note="初始创建",
            )
        )
        record_audit(
            db,
            action="test_case.create",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"创建测试用例：{case.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def update_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseUpdate
    ) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        data = body.model_dump(exclude_unset=True)
        change_note = data.pop("change_note", "")
        CaseService._validate_refs(
            db,
            project_id,
            suite_id=data.get("suite_id"),
            requirement_id=data.get("requirement_id"),
            scope_id=data.get("scope_id"),
            test_point_id=data.get("test_point_id"),
            api_definition_id=data.get("api_definition_id"),
            scenario_id=data.get("scenario_id"),
        )
        for k, v in data.items():
            setattr(case, k, v.strip() if k == "title" and isinstance(v, str) else v)
        case.version += 1
        db.add(
            TestCaseRevision(
                case_id=case.id,
                version=case.version,
                snapshot=build_case_snapshot(case),
                changed_by=auth.user_id,
                change_note=change_note or "更新用例",
            )
        )
        record_audit(
            db,
            action="test_case.update",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"更新测试用例：{case.title} (v{case.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def list_revisions(
        db: Session, auth: AuthContext, project_id: int, case_id: int
    ) -> list[TestCaseRevisionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id))
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        rows = db.scalars(
            select(TestCaseRevision)
            .where(TestCaseRevision.case_id == case_id)
            .order_by(TestCaseRevision.version.desc())
        ).all()
        return [TestCaseRevisionOut.model_validate(r) for r in rows]

    @staticmethod
    def rollback_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, target_version: int
    ) -> TestCaseOut:
        """将用例回滚至指定历史版本，并生成递增版本号的新快照保证版本一致性。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        rev = db.scalar(
            select(TestCaseRevision).where(
                TestCaseRevision.case_id == case_id, TestCaseRevision.version == target_version
            )
        )
        if rev is None:
            raise AppError(404, "CASE_REVISION_NOT_FOUND", f"用例版本 v{target_version} 不存在")
        snap = rev.snapshot or {}
        for field_name in (
            "title",
            "category",
            "case_type",
            "priority",
            "preconditions",
            "steps",
            "test_data",
            "expected_result",
            "assertions",
            "tags",
            "knowledge_refs",
            "is_idempotent",
        ):
            if field_name in snap:
                setattr(case, field_name, snap[field_name])
        case.version += 1
        db.add(
            TestCaseRevision(
                case_id=case.id,
                version=case.version,
                snapshot=build_case_snapshot(case),
                changed_by=auth.user_id,
                change_note=f"回滚至版本 v{target_version}",
            )
        )
        record_audit(
            db,
            action="test_case.rollback",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"测试用例回滚至 v{target_version}，生成 v{case.version}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def clone_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseCloneRequest
    ) -> TestCaseOut:
        """复制测试用例（深拷贝步骤/数据/断言并生成独立 v1 快照）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        src = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if src is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        target_suite_id = body.target_suite_id if body.target_suite_id is not None else src.suite_id
        CaseService._validate_refs(db, project_id, suite_id=target_suite_id)
        cloned = TestCase(
            project_id=project_id,
            suite_id=target_suite_id,
            requirement_id=src.requirement_id,
            scope_id=src.scope_id,
            test_point_id=src.test_point_id,
            api_definition_id=src.api_definition_id,
            scenario_id=src.scenario_id,
            title=(body.title or f"{src.title}（副本）").strip(),
            category=src.category,
            case_type=src.case_type,
            priority=src.priority,
            review_status="draft",
            preconditions=src.preconditions,
            steps=list(src.steps or []),
            test_data=dict(src.test_data or {}),
            expected_result=src.expected_result,
            assertions=list(src.assertions or []),
            tags=list(src.tags or []),
            knowledge_refs=list(src.knowledge_refs or []),
            is_idempotent=src.is_idempotent,
            sort_order=src.sort_order + 1,
            version=1,
            created_by=auth.user_id,
        )
        db.add(cloned)
        db.flush()
        db.add(
            TestCaseRevision(
                case_id=cloned.id,
                version=1,
                snapshot=build_case_snapshot(cloned),
                changed_by=auth.user_id,
                change_note=f"复制自用例 #{src.id}",
            )
        )
        record_audit(
            db,
            action="test_case.clone",
            resource_type="test_case",
            resource_id=cloned.id,
            summary=f"复制测试用例 #{src.id} -> #{cloned.id}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cloned)
        return TestCaseOut.model_validate(cloned)

    @staticmethod
    def review_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseReviewRequest
    ) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        case.review_status = body.review_status
        record_audit(
            db,
            action="test_case.review",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"评审测试用例：{case.title} -> {body.review_status}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={"comment": body.comment},
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def archive_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, *, restore: bool = False
    ) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        case.archived_at = None if restore else datetime.now(UTC)
        record_audit(
            db,
            action="test_case.restore_archive" if restore else "test_case.archive",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"{'恢复归档' if restore else '归档'}测试用例：{case.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def batch_update_cases(
        db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchUpdate
    ) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        CaseService._validate_refs(
            db,
            project_id,
            suite_id=body.suite_id,
            requirement_id=body.requirement_id,
            scope_id=body.scope_id,
            test_point_id=body.test_point_id,
        )
        cases = db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.id.in_(body.case_ids),
                TestCase.deleted_at.is_(None),
            )
        ).all()
        now = datetime.now(UTC)
        for c in cases:
            if body.suite_id is not None:
                c.suite_id = body.suite_id
            if body.requirement_id is not None:
                c.requirement_id = body.requirement_id
            if body.scope_id is not None:
                c.scope_id = body.scope_id
            if body.test_point_id is not None:
                c.test_point_id = body.test_point_id
            if body.category is not None:
                c.category = body.category
            if body.priority is not None:
                c.priority = body.priority
            if body.review_status is not None:
                c.review_status = body.review_status
            if body.tags is not None:
                c.tags = body.tags
            if body.archive is not None:
                c.archived_at = now if body.archive else None
            c.version += 1
            db.add(
                TestCaseRevision(
                    case_id=c.id,
                    version=c.version,
                    snapshot=build_case_snapshot(c),
                    changed_by=auth.user_id,
                    change_note="批量更新",
                )
            )
        record_audit(
            db,
            action="test_case.batch_update",
            resource_type="test_case",
            resource_id=project_id,
            summary=f"批量更新 {len(cases)} 条测试用例",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"updated": len(cases)}

    @staticmethod
    def batch_delete_cases(
        db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchDelete
    ) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        cases = db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.id.in_(body.case_ids),
                TestCase.deleted_at.is_(None),
            )
        ).all()
        now = datetime.now(UTC)
        for c in cases:
            c.deleted_at = now
        record_audit(
            db,
            action="test_case.batch_delete",
            resource_type="test_case",
            resource_id=project_id,
            summary=f"批量软删除 {len(cases)} 条测试用例",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": len(cases)}
