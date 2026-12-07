"""测试需求、树形测试范围、测试策略与需求覆盖率追踪服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestRequirement
from app.modules.test_management.schemas.requirements import (
    TestCoverageSummary,
    TestRequirementCreate,
    TestRequirementImportRequest,
    TestRequirementOut,
    TestRequirementUpdate,
    TestScopeCreate,
    TestScopeOut,
    TestScopeTreeNode,
    TestScopeUpdate,
    TestStrategyCreate,
    TestStrategyOut,
    TestStrategyUpdate,
)
from app.modules.test_management.services.requirement_coverage_service import RequirementCoverageService
from app.modules.test_management.services.requirement_scope_service import (
    RequirementScopeService,
    ensure_scope_refs,
)


class RequirementService:
    """需求、测试范围树、测试策略与覆盖率矩阵服务。"""

    @staticmethod
    def list_requirements(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        keyword: str | None = None,
        status: str | None = None,
        priority: str | None = None,
    ) -> PaginatedResponse[TestRequirementOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestRequirement).where(
            TestRequirement.project_id == project_id,
            TestRequirement.deleted_at.is_(None),
        )
        if status:
            stmt = stmt.where(TestRequirement.status == status)
        if priority:
            stmt = stmt.where(TestRequirement.priority == priority)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(TestRequirement.code.ilike(pattern), TestRequirement.title.ilike(pattern)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(TestRequirement.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[TestRequirementOut.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def create_requirement(
        db: Session, auth: AuthContext, project_id: int, body: TestRequirementCreate
    ) -> TestRequirementOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        dup = db.scalar(
            select(TestRequirement).where(
                TestRequirement.project_id == project_id,
                TestRequirement.code == body.code.strip(),
                TestRequirement.deleted_at.is_(None),
            )
        )
        if dup is not None:
            raise AppError(409, "REQUIREMENT_CODE_EXISTS", f"需求编号 {body.code} 已存在")
        req = TestRequirement(
            project_id=project_id,
            created_by=auth.user_id,
            **body.model_dump(),
        )
        req.code = req.code.strip()
        req.title = req.title.strip()
        db.add(req)
        db.flush()
        record_audit(
            db,
            action="test_requirement.create",
            resource_type="test_requirement",
            resource_id=req.id,
            summary=f"创建测试需求：{req.code} {req.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(req)
        return TestRequirementOut.model_validate(req)

    @staticmethod
    def import_requirements(
        db: Session, auth: AuthContext, project_id: int, body: TestRequirementImportRequest
    ) -> dict[str, Any]:
        """批量导入需求，支持按编号跳过或覆盖已有需求。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        created_ids: list[int] = []
        updated_ids: list[int] = []
        skipped_codes: list[str] = []
        for item in body.items:
            code = item.code.strip()
            existing = db.scalar(
                select(TestRequirement).where(
                    TestRequirement.project_id == project_id,
                    TestRequirement.code == code,
                    TestRequirement.deleted_at.is_(None),
                )
            )
            if existing is not None:
                if body.duplicate_strategy == "skip":
                    skipped_codes.append(code)
                    continue
                for k, v in item.model_dump().items():
                    setattr(existing, k, v.strip() if isinstance(v, str) and k in {"code", "title"} else v)
                updated_ids.append(existing.id)
            else:
                req = TestRequirement(project_id=project_id, created_by=auth.user_id, **item.model_dump())
                req.code = code
                req.title = req.title.strip()
                db.add(req)
                db.flush()
                created_ids.append(req.id)

        record_audit(
            db,
            action="test_requirement.import",
            resource_type="test_requirement",
            resource_id=project_id,
            summary=f"批量导入需求：新增 {len(created_ids)}，更新 {len(updated_ids)}，跳过 {len(skipped_codes)}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {
            "created": len(created_ids),
            "updated": len(updated_ids),
            "skipped": len(skipped_codes),
            "created_ids": created_ids,
            "updated_ids": updated_ids,
            "skipped_codes": skipped_codes,
        }

    @staticmethod
    def update_requirement(
        db: Session, auth: AuthContext, project_id: int, requirement_id: int, body: TestRequirementUpdate
    ) -> TestRequirementOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        req = db.scalar(
            select(TestRequirement).where(
                TestRequirement.id == requirement_id,
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
            )
        )
        if req is None:
            raise AppError(404, "REQUIREMENT_NOT_FOUND", "测试需求不存在")
        data = body.model_dump(exclude_unset=True)
        if "code" in data and data["code"] is not None:
            new_code = data["code"].strip()
            dup = db.scalar(
                select(TestRequirement).where(
                    TestRequirement.project_id == project_id,
                    TestRequirement.code == new_code,
                    TestRequirement.id != requirement_id,
                    TestRequirement.deleted_at.is_(None),
                )
            )
            if dup is not None:
                raise AppError(409, "REQUIREMENT_CODE_EXISTS", f"需求编号 {new_code} 已存在")
            data["code"] = new_code
        for k, v in data.items():
            setattr(req, k, v)
        record_audit(
            db,
            action="test_requirement.update",
            resource_type="test_requirement",
            resource_id=req.id,
            summary=f"更新测试需求：{req.code} {req.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(req)
        return TestRequirementOut.model_validate(req)

    @staticmethod
    def delete_requirement(db: Session, auth: AuthContext, project_id: int, requirement_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        req = db.scalar(
            select(TestRequirement).where(
                TestRequirement.id == requirement_id,
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
            )
        )
        if req is None:
            raise AppError(404, "REQUIREMENT_NOT_FOUND", "测试需求不存在")
        req.deleted_at = datetime.now(UTC)
        UnifiedRecycleBinService.record_soft_delete(
            db,
            organization_id=org_id,
            project_id=project_id,
            resource_type="test_requirement",
            resource_id=req.id,
            resource_key=req.code,
            resource_name=req.title,
            deleted_by=auth.user_id,
            deleted_by_name=auth.username,
            delete_source="test_requirement_delete",
            snapshot_json={"code": req.code, "priority": req.priority, "status": req.status},
        )
        record_audit(
            db,
            action="test_requirement.delete",
            resource_type="test_requirement",
            resource_id=req.id,
            summary=f"软删除测试需求：{req.code}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def _ensure_scope_refs(
        db: Session,
        project_id: int,
        requirement_id: int | None,
        parent_id: int | None,
        self_id: int | None = None,
    ) -> None:
        ensure_scope_refs(db, project_id, requirement_id, parent_id, self_id=self_id)

    @staticmethod
    def list_scopes(
        db: Session, auth: AuthContext, project_id: int, *, requirement_id: int | None = None
    ) -> list[TestScopeOut]:
        return RequirementScopeService.list_scopes(db, auth, project_id, requirement_id=requirement_id)

    @staticmethod
    def get_scope_tree(db: Session, auth: AuthContext, project_id: int) -> list[TestScopeTreeNode]:
        return RequirementScopeService.get_scope_tree(db, auth, project_id)

    @staticmethod
    def create_scope(db: Session, auth: AuthContext, project_id: int, body: TestScopeCreate) -> TestScopeOut:
        return RequirementScopeService.create_scope(db, auth, project_id, body)

    @staticmethod
    def update_scope(
        db: Session, auth: AuthContext, project_id: int, scope_id: int, body: TestScopeUpdate
    ) -> TestScopeOut:
        return RequirementScopeService.update_scope(db, auth, project_id, scope_id, body)

    @staticmethod
    def delete_scope(db: Session, auth: AuthContext, project_id: int, scope_id: int) -> dict[str, int]:
        return RequirementScopeService.delete_scope(db, auth, project_id, scope_id)

    @staticmethod
    def list_strategies(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        requirement_id: int | None = None,
        scope_id: int | None = None,
    ) -> list[TestStrategyOut]:
        return RequirementScopeService.list_strategies(
            db, auth, project_id, requirement_id=requirement_id, scope_id=scope_id
        )

    @staticmethod
    def create_strategy(db: Session, auth: AuthContext, project_id: int, body: TestStrategyCreate) -> TestStrategyOut:
        return RequirementScopeService.create_strategy(db, auth, project_id, body)

    @staticmethod
    def update_strategy(
        db: Session, auth: AuthContext, project_id: int, strategy_id: int, body: TestStrategyUpdate
    ) -> TestStrategyOut:
        return RequirementScopeService.update_strategy(db, auth, project_id, strategy_id, body)

    @staticmethod
    def delete_strategy(db: Session, auth: AuthContext, project_id: int, strategy_id: int) -> dict[str, int]:
        return RequirementScopeService.delete_strategy(db, auth, project_id, strategy_id)

    @staticmethod
    def get_coverage(
        db: Session, auth: AuthContext, project_id: int, *, days: int = 30, environment_id: int | None = None
    ) -> TestCoverageSummary:
        return RequirementCoverageService.get_coverage(db, auth, project_id, days=days, environment_id=environment_id)


__all__ = ["RequirementCoverageService", "RequirementScopeService", "RequirementService"]
