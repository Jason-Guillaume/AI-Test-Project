"""测试用例评审、归档与批量操作服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestCaseRevision
from app.modules.test_management.schemas.cases import (
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseOut,
    TestCaseReviewRequest,
)
from app.modules.test_management.services.case_revision_service import validate_case_refs
from app.modules.test_management.services.case_traceability import (
    preload_case_execution_link_keys,
    sync_legacy_execution_links,
)
from app.modules.test_management.services.common import build_case_snapshot


class CaseBatchService:
    """测试用例评审、归档与批量编辑/删除服务。"""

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
        validate_case_refs(
            db,
            project_id,
            suite_id=body.suite_id,
            requirement_id=body.requirement_id,
            scope_id=body.scope_id,
            test_point_id=body.test_point_id,
            api_definition_id=body.api_definition_id,
        )
        cases = db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.id.in_(body.case_ids),
                TestCase.deleted_at.is_(None),
            )
        ).all()
        now = datetime.now(UTC)
        patch_fields = (
            "suite_id",
            "requirement_id",
            "scope_id",
            "test_point_id",
            "api_definition_id",
            "case_type",
            "category",
            "priority",
            "review_status",
            "tags",
        )
        existing_links = (
            preload_case_execution_link_keys(db, project_id, [c.id for c in cases])
            if body.api_definition_id is not None
            else None
        )
        for c in cases:
            for field_name in patch_fields:
                value = getattr(body, field_name)
                if value is not None:
                    setattr(c, field_name, value)
            if body.api_definition_id is not None:
                sync_legacy_execution_links(db, c, auth.user_id, existing_links=existing_links)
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
            UnifiedRecycleBinService.record_soft_delete(
                db,
                organization_id=org_id,
                project_id=project_id,
                resource_type="test_case",
                resource_id=c.id,
                resource_key=c.external_id or f"TC-{c.id}",
                resource_name=c.title,
                deleted_by=auth.user_id,
                deleted_by_name=auth.username,
                delete_source="test_case_batch_delete",
                snapshot_json={"case_type": c.case_type, "priority": c.priority, "version": c.version},
            )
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
