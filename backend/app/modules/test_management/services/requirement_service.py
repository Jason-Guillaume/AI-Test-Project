"""测试需求、树形测试范围、测试策略与需求覆盖率追踪服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.models import TestResult
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    TestCase,
    TestPoint,
    TestRequirement,
    TestScope,
    TestStrategy,
)
from app.modules.test_management.schemas.requirements import (
    RequirementCoverageRow,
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


class RequirementService:
    """需求、测试范围树、测试策略与覆盖率矩阵服务。"""

    # ─── 测试需求 ─────────────────────────────────────────────────────────────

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

    # ─── 测试范围（树形组织） ─────────────────────────────────────────────────

    @staticmethod
    def _ensure_scope_refs(
        db: Session,
        project_id: int,
        requirement_id: int | None,
        parent_id: int | None,
        self_id: int | None = None,
    ) -> None:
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
            # 向上遍历防止成环
            cursor = parent.parent_id
            while cursor is not None:
                if self_id is not None and cursor == self_id:
                    raise AppError(400, "SCOPE_CYCLE_DETECTED", "测试范围层级存在循环引用")
                cursor = db.scalar(select(TestScope.parent_id).where(TestScope.id == cursor))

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
        RequirementService._ensure_scope_refs(db, project_id, body.requirement_id, body.parent_id)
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
        RequirementService._ensure_scope_refs(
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

    # ─── 测试策略 ─────────────────────────────────────────────────────────────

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
        if body.requirement_id is not None:
            if not db.scalar(
                select(TestRequirement.id).where(
                    TestRequirement.id == body.requirement_id,
                    TestRequirement.project_id == project_id,
                    TestRequirement.deleted_at.is_(None),
                )
            ):
                raise AppError(404, "REQUIREMENT_NOT_FOUND", "关联测试需求不存在")
        if body.scope_id is not None:
            if not db.scalar(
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

    # ─── 覆盖率追踪矩阵 ───────────────────────────────────────────────────────

    @staticmethod
    def get_coverage(db: Session, auth: AuthContext, project_id: int) -> TestCoverageSummary:
        """汇总 需求→范围→策略→测试点→测试用例→最近执行结果 的覆盖率矩阵。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        reqs = db.scalars(
            select(TestRequirement)
            .where(TestRequirement.project_id == project_id, TestRequirement.deleted_at.is_(None))
            .order_by(TestRequirement.id.asc())
        ).all()
        scopes = db.scalars(
            select(TestScope).where(TestScope.project_id == project_id, TestScope.deleted_at.is_(None))
        ).all()
        strategies = db.scalars(
            select(TestStrategy).where(TestStrategy.project_id == project_id, TestStrategy.deleted_at.is_(None))
        ).all()
        points = db.scalars(
            select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
        ).all()
        cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        ).all()
        results = db.scalars(
            select(TestResult)
            .where(TestResult.project_id == project_id, TestResult.case_id.is_not(None))
            .order_by(TestResult.id.desc())
        ).all()

        latest_status_by_case: dict[int, str] = {}
        for r in results:
            if r.case_id is not None and r.case_id not in latest_status_by_case:
                latest_status_by_case[r.case_id] = r.status

        cases_by_point: dict[int, list[TestCase]] = {}
        cases_by_req: dict[int, list[TestCase]] = {}
        for c in cases:
            if c.test_point_id is not None:
                cases_by_point.setdefault(c.test_point_id, []).append(c)
            if c.requirement_id is not None:
                cases_by_req.setdefault(c.requirement_id, []).append(c)

        rows: list[RequirementCoverageRow] = []
        covered_reqs = 0
        for req in reqs:
            req_scopes = [s for s in scopes if s.requirement_id == req.id]
            req_strategies = [s for s in strategies if s.requirement_id == req.id]
            req_points = [p for p in points if p.requirement_id == req.id]
            point_ids = {p.id for p in req_points}
            req_case_map: dict[int, TestCase] = {c.id: c for c in cases_by_req.get(req.id, [])}
            for pid in point_ids:
                for c in cases_by_point.get(pid, []):
                    req_case_map[c.id] = c
            req_cases = list(req_case_map.values())
            covered_pts = sum(1 for p in req_points if cases_by_point.get(p.id))
            passed = sum(1 for c in req_cases if latest_status_by_case.get(c.id) == "passed")
            failed = sum(1 for c in req_cases if latest_status_by_case.get(c.id) in {"failed", "error"})
            if req_cases:
                covered_reqs += 1
            rate = round((covered_pts / len(req_points)) * 100, 2) if req_points else (100.0 if req_cases else 0.0)
            rows.append(
                RequirementCoverageRow(
                    requirement_id=req.id,
                    code=req.code,
                    title=req.title,
                    scope_count=len(req_scopes),
                    strategy_count=len(req_strategies),
                    point_count=len(req_points),
                    case_count=len(req_cases),
                    covered_point_count=covered_pts,
                    latest_passed_cases=passed,
                    latest_failed_cases=failed,
                    point_coverage_rate=rate,
                )
            )

        total_points = len(points)
        covered_points = sum(1 for p in points if cases_by_point.get(p.id))
        return TestCoverageSummary(
            total_requirements=len(reqs),
            covered_requirements=covered_reqs,
            requirement_coverage_rate=round((covered_reqs / len(reqs)) * 100, 2) if reqs else 0.0,
            total_points=total_points,
            covered_points=covered_points,
            point_coverage_rate=round((covered_points / total_points) * 100, 2) if total_points else 0.0,
            total_cases=len(cases),
            rows=rows,
        )
