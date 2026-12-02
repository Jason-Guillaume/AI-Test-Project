"""测试点管理与追踪服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestPoint, TestRequirement, TestScope, TestStrategy
from app.modules.test_management.schemas.points import TestPointCreate, TestPointOut, TestPointUpdate


class PointService:
    """测试点 CRUD 与需求/范围/策略追踪服务。"""

    @staticmethod
    def _validate_refs(
        db: Session,
        project_id: int,
        requirement_id: int | None,
        scope_id: int | None,
        strategy_id: int | None,
    ) -> None:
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
                TestScope.id == scope_id,
                TestScope.project_id == project_id,
                TestScope.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "SCOPE_NOT_FOUND", "关联测试范围不存在")
        if strategy_id is not None and not db.scalar(
            select(TestStrategy.id).where(
                TestStrategy.id == strategy_id,
                TestStrategy.project_id == project_id,
                TestStrategy.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "STRATEGY_NOT_FOUND", "关联测试策略不存在")

    @staticmethod
    def list_points(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        requirement_id: int | None = None,
        scope_id: int | None = None,
        strategy_id: int | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[TestPointOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
        if requirement_id is not None:
            stmt = stmt.where(TestPoint.requirement_id == requirement_id)
        if scope_id is not None:
            stmt = stmt.where(TestPoint.scope_id == scope_id)
        if strategy_id is not None:
            stmt = stmt.where(TestPoint.strategy_id == strategy_id)
        if keyword:
            stmt = stmt.where(TestPoint.title.ilike(f"%{keyword.strip()}%"))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(TestPoint.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[TestPointOut.model_validate(p) for p in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def create_point(db: Session, auth: AuthContext, project_id: int, body: TestPointCreate) -> TestPointOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        PointService._validate_refs(db, project_id, body.requirement_id, body.scope_id, body.strategy_id)
        point = TestPoint(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        point.title = point.title.strip()
        db.add(point)
        db.flush()
        record_audit(
            db,
            action="test_point.create",
            resource_type="test_point",
            resource_id=point.id,
            summary=f"创建测试点：{point.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(point)
        return TestPointOut.model_validate(point)

    @staticmethod
    def update_point(
        db: Session, auth: AuthContext, project_id: int, point_id: int, body: TestPointUpdate
    ) -> TestPointOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        point = db.scalar(
            select(TestPoint).where(
                TestPoint.id == point_id,
                TestPoint.project_id == project_id,
                TestPoint.deleted_at.is_(None),
            )
        )
        if point is None:
            raise AppError(404, "TEST_POINT_NOT_FOUND", "测试点不存在")
        data = body.model_dump(exclude_unset=True)
        PointService._validate_refs(
            db,
            project_id,
            data.get("requirement_id", point.requirement_id),
            data.get("scope_id", point.scope_id),
            data.get("strategy_id", point.strategy_id),
        )
        for k, v in data.items():
            setattr(point, k, v)
        record_audit(
            db,
            action="test_point.update",
            resource_type="test_point",
            resource_id=point.id,
            summary=f"更新测试点：{point.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(point)
        return TestPointOut.model_validate(point)

    @staticmethod
    def delete_point(db: Session, auth: AuthContext, project_id: int, point_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        point = db.scalar(
            select(TestPoint).where(
                TestPoint.id == point_id,
                TestPoint.project_id == project_id,
                TestPoint.deleted_at.is_(None),
            )
        )
        if point is None:
            raise AppError(404, "TEST_POINT_NOT_FOUND", "测试点不存在")
        point.deleted_at = datetime.now(UTC)
        UnifiedRecycleBinService.record_soft_delete(
            db,
            organization_id=org_id,
            project_id=project_id,
            resource_type="test_point",
            resource_id=point.id,
            resource_key=f"TP-{point.id}",
            resource_name=point.title,
            deleted_by=auth.user_id,
            deleted_by_name=auth.username,
            delete_source="test_point_delete",
            snapshot_json={"category": point.category, "priority": point.priority, "requirement_id": point.requirement_id},
        )
        record_audit(
            db,
            action="test_point.delete",
            resource_type="test_point",
            resource_id=point.id,
            summary=f"软删除测试点：{point.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}
