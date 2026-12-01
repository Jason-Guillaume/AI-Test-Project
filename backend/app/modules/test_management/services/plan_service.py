"""测试计划编排、计划版本、统一执行、历史运行与重跑失败用例服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestPlan,
    TestPlanItem,
    TestScope,
    TestSuite,
)
from app.modules.test_management.schemas.suites_plans import (
    ExecuteRequest,
    TestPlanCreate,
    TestPlanDetailOut,
    TestPlanItemOut,
    TestPlanOut,
    TestPlanUpdate,
)
from app.modules.test_management.services.common import resolve_env_context
from app.modules.test_management.services.plan_executor_service import PlanExecutorService


def _validate_item_ids(
    db: Session,
    project_id: int,
    ids: list[int],
    model: type[Any],
    code: str,
    message: str,
) -> None:
    if not ids:
        return
    valid = set(
        db.scalars(
            select(model.id).where(
                model.project_id == project_id,
                model.id.in_(ids),
                model.deleted_at.is_(None),
            )
        ).all()
    )
    if len(valid) != len(set(ids)):
        raise AppError(404, code, message)


class PlanService:
    """测试计划管理、统一任务执行与失败用例重跑服务。"""

    @staticmethod
    def _replace_plan_items(
        db: Session,
        project_id: int,
        plan_id: int,
        *,
        scope_ids: list[int],
        suite_ids: list[int],
        case_ids: list[int],
        scenario_ids: list[int],
    ) -> list[TestPlanItem]:
        _validate_item_ids(db, project_id, scope_ids, TestScope, "SCOPE_NOT_FOUND", "计划关联的部分测试范围不存在")
        _validate_item_ids(db, project_id, suite_ids, TestSuite, "SUITE_NOT_FOUND", "计划关联的部分测试套件不存在")
        _validate_item_ids(db, project_id, case_ids, TestCase, "CASE_NOT_FOUND", "计划关联的部分测试用例不存在")
        _validate_item_ids(
            db, project_id, scenario_ids, BusinessScenario, "SCENARIO_NOT_FOUND", "计划关联的部分业务场景不存在"
        )

        db.execute(delete(TestPlanItem).where(TestPlanItem.plan_id == plan_id))
        items: list[TestPlanItem] = []
        order = 0
        for scid in scope_ids:
            order += 1
            items.append(TestPlanItem(plan_id=plan_id, scope_id=scid, sort_order=order))
        for sid in suite_ids:
            order += 1
            items.append(TestPlanItem(plan_id=plan_id, suite_id=sid, sort_order=order))
        for cid in case_ids:
            order += 1
            items.append(TestPlanItem(plan_id=plan_id, case_id=cid, sort_order=order))
        for bsid in scenario_ids:
            order += 1
            items.append(TestPlanItem(plan_id=plan_id, scenario_id=bsid, sort_order=order))
        db.add_all(items)
        db.flush()
        return items

    @staticmethod
    def list_plans(
        db: Session, auth: AuthContext, project_id: int, *, include_archived: bool = False
    ) -> list[TestPlanOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestPlan).where(TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None))
        if not include_archived:
            stmt = stmt.where(TestPlan.archived_at.is_(None))
        rows = db.scalars(stmt.order_by(TestPlan.id.desc())).all()
        return [TestPlanOut.model_validate(p) for p in rows]

    @staticmethod
    def get_plan_detail(db: Session, auth: AuthContext, project_id: int, plan_id: int) -> TestPlanDetailOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        plan = db.scalar(
            select(TestPlan).where(
                TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
            )
        )
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        items = db.scalars(
            select(TestPlanItem).where(TestPlanItem.plan_id == plan.id).order_by(TestPlanItem.sort_order.asc())
        ).all()
        out = TestPlanDetailOut.model_validate(plan)
        out.items = [TestPlanItemOut.model_validate(it) for it in items]
        return out

    @staticmethod
    def create_plan(db: Session, auth: AuthContext, project_id: int, body: TestPlanCreate) -> TestPlanOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if body.environment_id is not None:
            resolve_env_context(db, project_id, body.environment_id, {})
        plan = TestPlan(
            project_id=project_id,
            name=body.name.strip(),
            version_name=body.version_name.strip(),
            version=1,
            environment_id=body.environment_id,
            owner_user_id=body.owner_user_id or auth.user_id,
            description=body.description.strip(),
            execution_mode=body.execution_mode,
            max_concurrency=body.max_concurrency,
            execution_params=body.execution_params,
        )
        db.add(plan)
        db.flush()
        PlanService._replace_plan_items(
            db,
            project_id,
            plan.id,
            scope_ids=body.scope_ids,
            suite_ids=body.suite_ids,
            case_ids=body.case_ids,
            scenario_ids=body.scenario_ids,
        )
        record_audit(
            db,
            action="test_plan.create",
            resource_type="test_plan",
            resource_id=plan.id,
            summary=f"创建测试计划：{plan.name} (v{plan.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(plan)
        return TestPlanOut.model_validate(plan)

    @staticmethod
    def update_plan(
        db: Session, auth: AuthContext, project_id: int, plan_id: int, body: TestPlanUpdate
    ) -> TestPlanDetailOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = db.scalar(
            select(TestPlan).where(
                TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
            )
        )
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        data = body.model_dump(exclude_unset=True)
        if data.get("environment_id") is not None:
            resolve_env_context(db, project_id, data["environment_id"], {})

        item_keys = ("scope_ids", "suite_ids", "case_ids", "scenario_ids")
        has_item_update = any(k in data for k in item_keys)
        existing_items = db.scalars(
            select(TestPlanItem).where(TestPlanItem.plan_id == plan.id).order_by(TestPlanItem.sort_order.asc())
        ).all()
        scope_ids = data.pop("scope_ids", [i.scope_id for i in existing_items if i.scope_id])
        suite_ids = data.pop("suite_ids", [i.suite_id for i in existing_items if i.suite_id])
        case_ids = data.pop("case_ids", [i.case_id for i in existing_items if i.case_id])
        scenario_ids = data.pop("scenario_ids", [i.scenario_id for i in existing_items if i.scenario_id])

        for k, v in data.items():
            setattr(plan, k, v.strip() if k in {"name", "version_name", "description"} and isinstance(v, str) else v)
        plan.version += 1

        if has_item_update:
            items = PlanService._replace_plan_items(
                db,
                project_id,
                plan.id,
                scope_ids=scope_ids or [],
                suite_ids=suite_ids or [],
                case_ids=case_ids or [],
                scenario_ids=scenario_ids or [],
            )
        else:
            items = list(existing_items)

        record_audit(
            db,
            action="test_plan.update",
            resource_type="test_plan",
            resource_id=plan.id,
            summary=f"更新测试计划：{plan.name} (v{plan.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(plan)
        out = TestPlanDetailOut.model_validate(plan)
        out.items = [TestPlanItemOut.model_validate(it) for it in items]
        return out

    @staticmethod
    def delete_plan(db: Session, auth: AuthContext, project_id: int, plan_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = db.scalar(
            select(TestPlan).where(
                TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
            )
        )
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        plan.deleted_at = datetime.now(UTC)
        record_audit(
            db,
            action="test_plan.delete",
            resource_type="test_plan",
            resource_id=plan.id,
            summary=f"软删除测试计划：{plan.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def list_plan_runs(db: Session, auth: AuthContext, project_id: int, plan_id: int) -> list[TestRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        plan = db.scalar(select(TestPlan).where(TestPlan.id == plan_id, TestPlan.project_id == project_id))
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        rows = db.scalars(
            select(TestRun)
            .where(TestRun.project_id == project_id, TestRun.plan_id == plan_id)
            .order_by(TestRun.id.desc())
        ).all()
        return [TestRunOut.model_validate(r) for r in rows]

    @staticmethod
    def run_collection(
        db: Session,
        *,
        org_id: int,
        project_id: int,
        user_id: int,
        run_name: str,
        run_type: str,
        cases: list[TestCase],
        scenarios: list[BusinessScenario],
        body: ExecuteRequest,
        plan_id: int | None = None,
        suite_id: int | None = None,
        summary_extra: dict[str, Any] | None = None,
    ) -> TestRunOut:
        return PlanExecutorService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=user_id,
            run_name=run_name,
            run_type=run_type,
            cases=cases,
            scenarios=scenarios,
            body=body,
            plan_id=plan_id,
            suite_id=suite_id,
            summary_extra=summary_extra,
        )

    @staticmethod
    def execute_plan(
        db: Session, auth: AuthContext, project_id: int, plan_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        return PlanExecutorService.execute_plan(db, auth, project_id, plan_id, body)

    @staticmethod
    def rerun_failed_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        plan_id: int,
        source_run_id: int,
        body: ExecuteRequest,
    ) -> TestRunOut:
        return PlanExecutorService.rerun_failed_cases(db, auth, project_id, plan_id, source_run_id, body)


__all__ = ["PlanExecutorService", "PlanService"]
