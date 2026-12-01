"""树形测试范围与测试策略 CRUD 服务。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    TestRequirement,
    TestScope,
    TestStrategy,
)
from app.modules.test_management.schemas.requirements import (
    TestScopeCreate,
    TestScopeOut,
    TestScopeTreeNode,
    TestScopeUpdate,
    TestStrategyCreate,
    TestStrategyOut,
    TestStrategyUpdate,
)


def ensure_scope_refs(
    db: Session,
    project_id: int,
    requirement_id: int | None,
    parent_id: int | None,
    self_id: int | None = None,
) -> None:
    """校验测试范围关联的需求与父节点是否存在且不成环。"""
    if requirement_id is not None:
        req = db.scalar(
            select(TestRequirement.id).where(
                TestRequirement.id == requirement_id,
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
            )
        )
        if req is None:
            raise AppError(404, "REQUIREMENT_NOT_FOUND", "关联测试需求不存在")
    if parent_id is not None:
        if self_id is not None and parent_id == self_id:
            raise AppError(400, "INVALID_PARENT_SCOPE", "测试范围不能将自身设为父节点")
        parent = db.scalar(
            select(TestScope).where(
                TestScope.id == parent_id,
                TestScope.project_id == project_id,
                TestScope.deleted_at.is_(None),
            )
        )
        if parent is None:
            raise AppError(404, "PARENT_SCOPE_NOT_FOUND", "父级测试范围不存在")
        cursor = parent.parent_id
        while cursor is not None:
            if self_id is not None and cursor == self_id:
                raise AppError(400, "SCOPE_CYCLE_DETECTED", "测试范围层级存在循环引用")
            cursor = db.scalar(select(TestScope.parent_id).where(TestScope.id == cursor))


class RequirementScopeService:
    """测试范围树与测试策略管理服务。"""

    @staticmethod
    def list_scopes(
        db: Session, auth: AuthContext, project_id: int, *, requirement_id: int | None = None
    ) -> list[TestScopeOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestScope).where(TestScope.project_id == project_id, TestScope.deleted_at.is_(None))
        if requirement_id is not None:
            stmt = stmt.where(TestScope.requirement_id == requirement_id)
        rows = db.scalars(stmt.order_by(TestScope.sort_order.asc(), TestScope.id.asc())).all()
        return [TestScopeOut.model_validate(s) for s in rows]

    @staticmethod
    def get_scope_tree(db: Session, auth: AuthContext, project_id: int) -> list[TestScopeTreeNode]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(TestScope)
            .where(TestScope.project_id == project_id, TestScope.deleted_at.is_(None))
            .order_by(TestScope.sort_order.asc(), TestScope.id.asc())
        ).all()
        nodes = {r.id: TestScopeTreeNode.model_validate(r) for r in rows}
        roots: list[TestScopeTreeNode] = []
        for r in rows:
            node = nodes[r.id]
            if r.parent_id and r.parent_id in nodes:
                nodes[r.parent_id].children.append(node)
            else:
                roots.append(node)
        return roots

    @staticmethod
    def create_scope(db: Session, auth: AuthContext, project_id: int, body: TestScopeCreate) -> TestScopeOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        ensure_scope_refs(db, project_id, body.requirement_id, body.parent_id)
        scope = TestScope(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        scope.name = scope.name.strip()
        db.add(scope)
        db.flush()
        record_audit(
            db,
            action="test_scope.create",
            resource_type="test_scope",
            resource_id=scope.id,
            summary=f"创建测试范围：{scope.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(scope)
        return TestScopeOut.model_validate(scope)

    @staticmethod
    def update_scope(
        db: Session, auth: AuthContext, project_id: int, scope_id: int, body: TestScopeUpdate
    ) -> TestScopeOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        scope = db.scalar(
            select(TestScope).where(
                TestScope.id == scope_id,
                TestScope.project_id == project_id,
                TestScope.deleted_at.is_(None),
            )
        )
        if scope is None:
            raise AppError(404, "SCOPE_NOT_FOUND", "测试范围不存在")
        data = body.model_dump(exclude_unset=True)
        ensure_scope_refs(
            db,
            project_id,
            data.get("requirement_id", scope.requirement_id),
            data.get("parent_id", scope.parent_id),
            self_id=scope_id,
        )
        for k, v in data.items():
            setattr(scope, k, v)
        record_audit(
            db,
            action="test_scope.update",
            resource_type="test_scope",
            resource_id=scope.id,
            summary=f"更新测试范围：{scope.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(scope)
        return TestScopeOut.model_validate(scope)

    @staticmethod
    def delete_scope(db: Session, auth: AuthContext, project_id: int, scope_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        scope = db.scalar(
            select(TestScope).where(
                TestScope.id == scope_id,
                TestScope.project_id == project_id,
                TestScope.deleted_at.is_(None),
            )
        )
        if scope is None:
            raise AppError(404, "SCOPE_NOT_FOUND", "测试范围不存在")
        scope.deleted_at = datetime.now(UTC)
        record_audit(
            db,
            action="test_scope.delete",
            resource_type="test_scope",
            resource_id=scope.id,
            summary=f"软删除测试范围：{scope.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def list_strategies(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        requirement_id: int | None = None,
        scope_id: int | None = None,
    ) -> list[TestStrategyOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestStrategy).where(TestStrategy.project_id == project_id, TestStrategy.deleted_at.is_(None))
        if requirement_id is not None:
            stmt = stmt.where(TestStrategy.requirement_id == requirement_id)
        if scope_id is not None:
            stmt = stmt.where(TestStrategy.scope_id == scope_id)
        rows = db.scalars(stmt.order_by(TestStrategy.id.desc())).all()
        return [TestStrategyOut.model_validate(s) for s in rows]

    @staticmethod
    def create_strategy(db: Session, auth: AuthContext, project_id: int, body: TestStrategyCreate) -> TestStrategyOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if body.requirement_id is not None and not db.scalar(
            select(TestRequirement.id).where(
                TestRequirement.id == body.requirement_id,
                TestRequirement.project_id == project_id,
                TestRequirement.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "REQUIREMENT_NOT_FOUND", "关联测试需求不存在")
        if body.scope_id is not None and not db.scalar(
            select(TestScope.id).where(
                TestScope.id == body.scope_id,
                TestScope.project_id == project_id,
                TestScope.deleted_at.is_(None),
            )
        ):
            raise AppError(404, "SCOPE_NOT_FOUND", "关联测试范围不存在")
        strategy = TestStrategy(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        strategy.name = strategy.name.strip()
        db.add(strategy)
        db.flush()
        record_audit(
            db,
            action="test_strategy.create",
            resource_type="test_strategy",
            resource_id=strategy.id,
            summary=f"创建测试策略：{strategy.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(strategy)
        return TestStrategyOut.model_validate(strategy)

    @staticmethod
    def update_strategy(
        db: Session, auth: AuthContext, project_id: int, strategy_id: int, body: TestStrategyUpdate
    ) -> TestStrategyOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        strategy = db.scalar(
            select(TestStrategy).where(
                TestStrategy.id == strategy_id,
                TestStrategy.project_id == project_id,
                TestStrategy.deleted_at.is_(None),
            )
        )
        if strategy is None:
            raise AppError(404, "STRATEGY_NOT_FOUND", "测试策略不存在")
        for k, v in body.model_dump(exclude_unset=True).items():
            setattr(strategy, k, v)
        record_audit(
            db,
            action="test_strategy.update",
            resource_type="test_strategy",
            resource_id=strategy.id,
            summary=f"更新测试策略：{strategy.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(strategy)
        return TestStrategyOut.model_validate(strategy)

    @staticmethod
    def delete_strategy(db: Session, auth: AuthContext, project_id: int, strategy_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        strategy = db.scalar(
            select(TestStrategy).where(
                TestStrategy.id == strategy_id,
                TestStrategy.project_id == project_id,
                TestStrategy.deleted_at.is_(None),
            )
        )
        if strategy is None:
            raise AppError(404, "STRATEGY_NOT_FOUND", "测试策略不存在")
        strategy.deleted_at = datetime.now(UTC)
        record_audit(
            db,
            action="test_strategy.delete",
            resource_type="test_strategy",
            resource_id=strategy.id,
            summary=f"软删除测试策略：{strategy.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}
