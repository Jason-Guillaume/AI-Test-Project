"""测试用例版本历史、回滚与复制服务。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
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
    TestCaseCloneRequest,
    TestCaseDiffOut,
    TestCaseFieldDiff,
    TestCaseOut,
    TestCaseRevisionOut,
)
from app.modules.test_management.services.common import build_case_snapshot

ROLLBACK_SNAPSHOT_FIELDS = (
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
)


def validate_case_refs(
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
    """校验用例关联的套件、需求、范围、测试点、接口定义与业务场景是否存在。"""
    checks = [
        (suite_id, TestSuite, "SUITE_NOT_FOUND", "关联测试套件不存在"),
        (requirement_id, TestRequirement, "REQUIREMENT_NOT_FOUND", "关联测试需求不存在"),
        (scope_id, TestScope, "SCOPE_NOT_FOUND", "关联测试范围不存在"),
        (test_point_id, TestPoint, "TEST_POINT_NOT_FOUND", "关联测试点不存在"),
        (api_definition_id, ApiDefinition, "API_DEFINITION_NOT_FOUND", "关联接口定义不存在"),
        (scenario_id, BusinessScenario, "SCENARIO_NOT_FOUND", "关联业务场景不存在"),
    ]
    for target_id, model, code, message in checks:
        if target_id is not None and not db.scalar(
            select(model.id).where(
                model.id == target_id,
                model.project_id == project_id,
                model.deleted_at.is_(None),
            )
        ):
            raise AppError(404, code, message)


class CaseRevisionService:
    """测试用例版本历史、回滚与复制服务。"""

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
    def diff_revisions(
        db: Session,
        auth: AuthContext,
        project_id: int,
        case_id: int,
        *,
        from_version: int,
        to_version: int,
    ) -> TestCaseDiffOut:
        """对比测试用例两个历史版本快照，返回结构化字段差异。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id))
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        rev_from = db.scalar(
            select(TestCaseRevision).where(
                TestCaseRevision.case_id == case_id, TestCaseRevision.version == from_version
            )
        )
        if rev_from is None:
            raise AppError(404, "CASE_REVISION_NOT_FOUND", f"用例版本 v{from_version} 不存在")
        rev_to = db.scalar(
            select(TestCaseRevision).where(
                TestCaseRevision.case_id == case_id, TestCaseRevision.version == to_version
            )
        )
        if rev_to is None:
            raise AppError(404, "CASE_REVISION_NOT_FOUND", f"用例版本 v{to_version} 不存在")

        snap_from = dict(rev_from.snapshot or {})
        snap_to = dict(rev_to.snapshot or {})
        ordered_keys = list(ROLLBACK_SNAPSHOT_FIELDS) + sorted(
            k for k in (set(snap_from.keys()) | set(snap_to.keys())) if k not in ROLLBACK_SNAPSHOT_FIELDS
        )
        diffs: list[TestCaseFieldDiff] = []
        changed_fields: list[str] = []
        for field_name in ordered_keys:
            if field_name not in snap_from and field_name not in snap_to:
                continue
            before_val = snap_from.get(field_name)
            after_val = snap_to.get(field_name)
            is_changed = before_val != after_val
            if is_changed:
                changed_fields.append(field_name)
            diffs.append(
                TestCaseFieldDiff(field=field_name, before=before_val, after=after_val, changed=is_changed)
            )
        return TestCaseDiffOut(
            case_id=case_id,
            from_version=from_version,
            to_version=to_version,
            changed_fields=changed_fields,
            diffs=diffs,
            from_snapshot=snap_from,
            to_snapshot=snap_to,
        )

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
        for field_name in ROLLBACK_SNAPSHOT_FIELDS:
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
        validate_case_refs(db, project_id, suite_id=target_suite_id)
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
