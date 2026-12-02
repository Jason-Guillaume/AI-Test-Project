"""接口定义软删除统一回收站注册契约实现（api_definition）。

采用 SQLAlchemy Core 轻表只读检查关联测试用例，彻底避免 api_testing 与 test_management 循环依赖。
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.api_testing.models import ApiDefinition
from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)

# SQLAlchemy Core 轻表定义只读查询 test_cases，避免跨模块 ORM 循环依赖
TEST_CASES_LIGHT_TABLE = sa.table(
    "test_cases",
    sa.column("id", sa.Integer),
    sa.column("project_id", sa.Integer),
    sa.column("suite_id", sa.Integer),
    sa.column("api_definition_id", sa.Integer),
    sa.column("title", sa.String),
    sa.column("case_type", sa.String),
    sa.column("priority", sa.String),
    sa.column("review_status", sa.String),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)


class ApiDefinitionSoftDeleteHandler:
    """接口定义软删除与统一回收站契约处理器。"""

    resource_type = "api_definition"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        api = db.scalar(
            select(ApiDefinition).where(ApiDefinition.id == resource_id, ApiDefinition.project_id == project_id)
        )
        if api is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="接口定义记录已不存在")
        dup = db.scalar(
            select(ApiDefinition.id).where(
                ApiDefinition.project_id == project_id,
                ApiDefinition.method == api.method,
                ApiDefinition.path == api.path,
                ApiDefinition.id != api.id,
                ApiDefinition.deleted_at.is_(None),
            )
        )
        if dup is not None:
            return RestoreCheckResult(
                can_restore=False,
                conflict_reason=f"接口 {api.method} {api.path} 与现有有效接口定义冲突",
            )
        return RestoreCheckResult(can_restore=True)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        api = db.scalar(
            select(ApiDefinition).where(ApiDefinition.id == resource_id, ApiDefinition.project_id == project_id)
        )
        if api is None:
            return RestoreOutcome(restored=False, detail="接口定义记录不存在")
        check = self.check_restore(db, project_id=project_id, resource_id=resource_id)
        renamed_key = ""
        if not check.can_restore:
            if conflict_strategy != "rename":
                return RestoreOutcome(restored=False, detail=check.conflict_reason)
            suffix = 1
            candidate = f"{api.path.rstrip('/')}-restored-{api.id}"
            while db.scalar(
                select(ApiDefinition.id).where(
                    ApiDefinition.project_id == project_id,
                    ApiDefinition.method == api.method,
                    ApiDefinition.path == candidate,
                    ApiDefinition.deleted_at.is_(None),
                )
            ):
                suffix += 1
                candidate = f"{api.path.rstrip('/')}-restored-{api.id}-{suffix}"
            api.path = candidate[:500]
            renamed_key = f"{api.method} {api.path}"
        api.deleted_at = None
        db.flush()
        return RestoreOutcome(restored=True, renamed_key=renamed_key)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        linked_count = (
            db.scalar(
                sa.select(func.count(TEST_CASES_LIGHT_TABLE.c.id)).where(
                    TEST_CASES_LIGHT_TABLE.c.project_id == project_id,
                    TEST_CASES_LIGHT_TABLE.c.api_definition_id == resource_id,
                    TEST_CASES_LIGHT_TABLE.c.deleted_at.is_(None),
                )
            )
            or 0
        )
        if linked_count > 0:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=[f"存在 {linked_count} 条有效测试用例仍关联该接口定义，请先解除关联或删除用例"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        api = db.scalar(
            select(ApiDefinition).where(ApiDefinition.id == resource_id, ApiDefinition.project_id == project_id)
        )
        if api is None:
            return False
        db.delete(api)
        db.flush()
        return True


soft_delete_registry.register(ApiDefinitionSoftDeleteHandler())
