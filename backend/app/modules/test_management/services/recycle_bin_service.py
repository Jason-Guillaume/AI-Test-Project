"""测试资产统一软删除回收站与资源恢复服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestPlan,
    TestPoint,
    TestRequirement,
    TestScope,
    TestStrategy,
    TestSuite,
)
from app.modules.test_management.schemas.recycle_bin import (
    RecycleBinActionOut,
    RecycleBinActionRequest,
    RecycleBinItemOut,
    RecycleResourceType,
)

_MODEL_MAP: dict[RecycleResourceType, tuple[type[Any], str]] = {
    "requirement": (TestRequirement, "title"),
    "scope": (TestScope, "name"),
    "strategy": (TestStrategy, "name"),
    "test_point": (TestPoint, "title"),
    "test_case": (TestCase, "title"),
    "test_suite": (TestSuite, "name"),
    "test_plan": (TestPlan, "name"),
    "business_scenario": (BusinessScenario, "name"),
}


_UNIFIED_TYPE_MAP: dict[RecycleResourceType, str] = {
    "requirement": "test_requirement",
    "test_point": "test_point",
    "test_case": "test_case",
    "business_scenario": "business_scenario",
}


class RecycleBinService:
    """统一软删除回收站列表、恢复与物理彻底清理契约服务。"""

    @staticmethod
    def list_deleted(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        resource_type: RecycleResourceType | None = None,
    ) -> list[RecycleBinItemOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        types = [resource_type] if resource_type else list(_MODEL_MAP.keys())
        items: list[RecycleBinItemOut] = []
        for rtype in types:
            model_cls, title_attr = _MODEL_MAP[rtype]
            rows = db.scalars(
                select(model_cls)
                .where(model_cls.project_id == project_id, model_cls.deleted_at.is_not(None))
                .order_by(model_cls.deleted_at.desc())
            ).all()
            for row in rows:
                items.append(
                    RecycleBinItemOut(
                        resource_type=rtype,
                        resource_id=row.id,
                        title=getattr(row, title_attr),
                        deleted_at=row.deleted_at,
                    )
                )
        items.sort(key=lambda x: x.deleted_at, reverse=True)
        return items

    @staticmethod
    def restore(
        db: Session, auth: AuthContext, project_id: int, body: RecycleBinActionRequest
    ) -> RecycleBinActionOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        model_cls, _ = _MODEL_MAP[body.resource_type]
        rows = db.scalars(
            select(model_cls).where(
                model_cls.project_id == project_id,
                model_cls.id.in_(body.resource_ids),
                model_cls.deleted_at.is_not(None),
            )
        ).all()
        affected_ids: list[int] = []
        unified_type = _UNIFIED_TYPE_MAP.get(body.resource_type)
        for row in rows:
            row.deleted_at = None
            affected_ids.append(row.id)
            if unified_type is not None:
                UnifiedRecycleBinService.mark_restored_by_resource(
                    db,
                    project_id=project_id,
                    resource_type=unified_type,
                    resource_id=row.id,
                    restored_by=auth.user_id,
                )
        record_audit(
            db,
            action="recycle_bin.restore",
            resource_type=body.resource_type,
            resource_id=project_id,
            summary=f"从回收站恢复 {len(affected_ids)} 条 {body.resource_type}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={"resource_ids": affected_ids},
        )
        db.commit()
        return RecycleBinActionOut(
            resource_type=body.resource_type,
            affected=len(affected_ids),
            affected_ids=affected_ids,
        )

    @staticmethod
    def purge(
        db: Session, auth: AuthContext, project_id: int, body: RecycleBinActionRequest
    ) -> RecycleBinActionOut:
        """物理彻底清理回收站中已软删除资源（仅项目 owner 可执行）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        model_cls, _ = _MODEL_MAP[body.resource_type]
        rows = db.scalars(
            select(model_cls).where(
                model_cls.project_id == project_id,
                model_cls.id.in_(body.resource_ids),
                model_cls.deleted_at.is_not(None),
            )
        ).all()
        affected_ids: list[int] = []
        for row in rows:
            affected_ids.append(row.id)
            db.delete(row)
        record_audit(
            db,
            action="recycle_bin.purge",
            resource_type=body.resource_type,
            resource_id=project_id,
            summary=f"彻底清理 {len(affected_ids)} 条 {body.resource_type}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
            detail={"resource_ids": affected_ids},
        )
        db.commit()
        return RecycleBinActionOut(
            resource_type=body.resource_type,
            affected=len(affected_ids),
            affected_ids=affected_ids,
        )
