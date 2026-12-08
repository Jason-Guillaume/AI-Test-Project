"""测试用例管理、版本快照/回滚、复制、批量操作与归档服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import TestCase, TestCaseRevision
from app.modules.test_management.schemas.cases import (
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseCloneRequest,
    TestCaseCreate,
    TestCaseDiffOut,
    TestCaseOut,
    TestCaseReviewRequest,
    TestCaseRevisionOut,
    TestCaseUpdate,
)
from app.modules.test_management.services.case_batch_service import CaseBatchService
from app.modules.test_management.services.case_revision_service import (
    CaseRevisionService,
    validate_case_refs,
)
from app.modules.test_management.services.case_traceability import (
    reconcile_requirement_point,
    sync_legacy_execution_links,
)
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.export_service import resolve_descendant_suite_ids

_CASE_SORT_COLUMNS = {
    "id": TestCase.id,
    "external_id": TestCase.external_id,
    "title": TestCase.title,
    "priority": TestCase.priority,
    "updated_at": TestCase.updated_at,
    "sort_order": TestCase.sort_order,
}


def _build_case_order_clauses(sort_by: str, sort_order: str) -> list:
    """构建稳定的用例排序子句；external_id 使用 PostgreSQL 20 位自然排序并将空/纯空白编号置后。"""
    is_asc = sort_order == "asc"
    if sort_by == "external_id":
        trimmed = func.btrim(func.coalesce(TestCase.external_id, ""))
        empty_last = case((trimmed == "", 1), else_=0)
        padded = func.regexp_replace(
            func.regexp_replace(func.lower(trimmed), "([0-9]+)", "00000000000000000000\\1", "g"),
            "0+([0-9]{20})",
            "\\1",
            "g",
        )
        return [
            empty_last.asc(),
            padded.asc() if is_asc else padded.desc(),
            trimmed.asc() if is_asc else trimmed.desc(),
            TestCase.id.asc() if is_asc else TestCase.id.desc(),
        ]
    sort_col = _CASE_SORT_COLUMNS.get(sort_by, TestCase.sort_order)
    return [sort_col.asc() if is_asc else sort_col.desc(), TestCase.id.desc()]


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
        validate_case_refs(
            db,
            project_id,
            suite_id=suite_id,
            requirement_id=requirement_id,
            scope_id=scope_id,
            test_point_id=test_point_id,
            api_definition_id=api_definition_id,
            scenario_id=scenario_id,
        )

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
        api_definition_id: int | None = None,
        case_type: str | None = None,
        category: str | None = None,
        priority: str | None = None,
        review_status: str | None = None,
        tag: str | None = None,
        keyword: str | None = None,
        include_archived: bool = False,
        archived_only: bool = False,
        include_descendants: bool = True,
        sort_by: str = "sort_order",
        sort_order: str = "asc",
    ) -> PaginatedResponse[TestCaseOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        if archived_only:
            stmt = stmt.where(TestCase.archived_at.is_not(None))
        elif not include_archived:
            stmt = stmt.where(TestCase.archived_at.is_(None))
        if suite_id is not None:
            if include_descendants:
                suite_ids = resolve_descendant_suite_ids(db, project_id, suite_id)
                stmt = stmt.where(TestCase.suite_id.in_(suite_ids))
            else:
                stmt = stmt.where(TestCase.suite_id == suite_id)
        if requirement_id is not None:
            stmt = stmt.where(TestCase.requirement_id == requirement_id)
        if scope_id is not None:
            stmt = stmt.where(TestCase.scope_id == scope_id)
        if test_point_id is not None:
            stmt = stmt.where(TestCase.test_point_id == test_point_id)
        if api_definition_id is not None:
            link_exists = exists(
                select(TestCaseExecutionLink.id).where(
                    TestCaseExecutionLink.project_id == project_id,
                    TestCaseExecutionLink.case_id == TestCase.id,
                    TestCaseExecutionLink.asset_type == "api_definition",
                    TestCaseExecutionLink.asset_id == api_definition_id,
                    TestCaseExecutionLink.status == "active",
                )
            )
            stmt = stmt.where(or_(TestCase.api_definition_id == api_definition_id, link_exists))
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
            stmt.order_by(*_build_case_order_clauses(sort_by, sort_order))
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
        validate_case_refs(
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
        reconcile_requirement_point(db, case)
        db.add(case)
        db.flush()
        sync_legacy_execution_links(db, case, auth.user_id)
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
        expected_version = data.pop("expected_version", None)
        if expected_version is not None and case.version != expected_version:
            raise AppError(
                409,
                "TARGET_RESOURCE_CONFLICT",
                f"测试用例已被更新至版本 v{case.version}，请刷新合并后再提交",
            )
        change_note = data.pop("change_note", "")
        validate_case_refs(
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
        reconcile_requirement_point(db, case)
        sync_legacy_execution_links(db, case, auth.user_id)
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
    def delete_case(db: Session, auth: AuthContext, project_id: int, case_id: int) -> dict[str, int]:
        """软删除单条测试用例并同步登记至统一回收站与操作审计。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        case.deleted_at = datetime.now(UTC)
        UnifiedRecycleBinService.record_soft_delete(
            db,
            organization_id=org_id,
            project_id=project_id,
            resource_type="test_case",
            resource_id=case.id,
            resource_key=case.external_id or f"TC-{case.id}",
            resource_name=case.title,
            deleted_by=auth.user_id,
            deleted_by_name=auth.username,
            delete_source="test_case_delete",
            snapshot_json={
                "case_type": case.case_type,
                "priority": case.priority,
                "version": case.version,
                "suite_id": case.suite_id,
            },
        )
        record_audit(
            db,
            action="test_case.delete",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"软删除测试用例：{case.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def list_revisions(
        db: Session, auth: AuthContext, project_id: int, case_id: int
    ) -> list[TestCaseRevisionOut]:
        return CaseRevisionService.list_revisions(db, auth, project_id, case_id)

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
        return CaseRevisionService.diff_revisions(
            db, auth, project_id, case_id, from_version=from_version, to_version=to_version
        )

    @staticmethod
    def rollback_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, target_version: int
    ) -> TestCaseOut:
        return CaseRevisionService.rollback_case(db, auth, project_id, case_id, target_version)

    @staticmethod
    def clone_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseCloneRequest
    ) -> TestCaseOut:
        return CaseRevisionService.clone_case(db, auth, project_id, case_id, body)

    @staticmethod
    def review_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseReviewRequest
    ) -> TestCaseOut:
        return CaseBatchService.review_case(db, auth, project_id, case_id, body)

    @staticmethod
    def archive_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, *, restore: bool = False
    ) -> TestCaseOut:
        return CaseBatchService.archive_case(db, auth, project_id, case_id, restore=restore)

    @staticmethod
    def batch_update_cases(
        db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchUpdate
    ) -> dict[str, int]:
        return CaseBatchService.batch_update_cases(db, auth, project_id, body)

    @staticmethod
    def batch_delete_cases(
        db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchDelete
    ) -> dict[str, int]:
        return CaseBatchService.batch_delete_cases(db, auth, project_id, body)


__all__ = ["CaseBatchService", "CaseRevisionService", "CaseService"]
