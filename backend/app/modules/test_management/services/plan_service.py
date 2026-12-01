"""测试计划编排、计划版本、统一执行、历史运行与重跑失败用例服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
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
from app.modules.test_management.services.common import execute_api_step, resolve_env_context
from app.modules.test_management.services.scenario_service import ScenarioService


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
        # 校验全部引用均归属当前项目且未软删除
        if scope_ids:
            valid = set(
                db.scalars(
                    select(TestScope.id).where(
                        TestScope.project_id == project_id,
                        TestScope.id.in_(scope_ids),
                        TestScope.deleted_at.is_(None),
                    )
                ).all()
            )
            if len(valid) != len(set(scope_ids)):
                raise AppError(404, "SCOPE_NOT_FOUND", "计划关联的部分测试范围不存在")
        if suite_ids:
            valid = set(
                db.scalars(
                    select(TestSuite.id).where(
                        TestSuite.project_id == project_id,
                        TestSuite.id.in_(suite_ids),
                        TestSuite.deleted_at.is_(None),
                    )
                ).all()
            )
            if len(valid) != len(set(suite_ids)):
                raise AppError(404, "SUITE_NOT_FOUND", "计划关联的部分测试套件不存在")
        if case_ids:
            valid = set(
                db.scalars(
                    select(TestCase.id).where(
                        TestCase.project_id == project_id,
                        TestCase.id.in_(case_ids),
                        TestCase.deleted_at.is_(None),
                    )
                ).all()
            )
            if len(valid) != len(set(case_ids)):
                raise AppError(404, "CASE_NOT_FOUND", "计划关联的部分测试用例不存在")
        if scenario_ids:
            valid = set(
                db.scalars(
                    select(BusinessScenario.id).where(
                        BusinessScenario.project_id == project_id,
                        BusinessScenario.id.in_(scenario_ids),
                        BusinessScenario.deleted_at.is_(None),
                    )
                ).all()
            )
            if len(valid) != len(set(scenario_ids)):
                raise AppError(404, "SCENARIO_NOT_FOUND", "计划关联的部分业务场景不存在")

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
        """统一执行用例与业务场景集合，严格接入 ExecutionService（Job/TestRun/TestResult）。"""
        payload = {
            "plan_id": plan_id,
            "suite_id": suite_id,
            "case_count": len(cases),
            "scenario_count": len(scenarios),
            "execution_mode": body.execution_mode or "serial",
            "max_concurrency": body.max_concurrency or 4,
        }
        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type=run_type,
            user_id=user_id,
            payload=payload,
            idempotency_key=body.idempotency_key,
            max_retries=body.max_retries,
        )
        if body.idempotency_key:
            existing_run = db.scalar(select(TestRun).where(TestRun.job_id == job.id))
            if existing_run is not None:
                return TestRunOut.model_validate(existing_run)

        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type=run_type,
            name=run_name,
            user_id=user_id,
            job_id=job.id,
            plan_id=plan_id,
            suite_id=suite_id,
            environment_id=body.environment_id,
        )
        base_url, env_headers, base_vars = resolve_env_context(db, project_id, body.environment_id, body.variables)

        for case in cases:
            ctx = {**base_vars, **(case.test_data or {})}
            if case.case_type == "api" and case.api_definition_id:
                api = db.scalar(
                    select(ApiDefinition).where(
                        ApiDefinition.id == case.api_definition_id,
                        ApiDefinition.project_id == project_id,
                        ApiDefinition.deleted_at.is_(None),
                    )
                )
                if api is None:
                    ExecutionService.add_result(
                        db,
                        run=run,
                        case_id=case.id,
                        case_title=case.title,
                        status="failed",
                        error_message="关联接口不存在",
                    )
                    continue
                ok, elapsed, log, err = execute_api_step(
                    db,
                    project_id=project_id,
                    api=api,
                    base_url=base_url,
                    env_headers=env_headers,
                    context_vars=ctx,
                    assertions=case.assertions or [],
                    extract_rules=[],
                    body_override=case.test_data.get("body") if isinstance(case.test_data, dict) else None,
                    timeout_seconds=body.timeout_seconds,
                    is_idempotent=case.is_idempotent,
                    max_retries=body.max_retries,
                )
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_id=case.id,
                    case_title=case.title,
                    status="passed" if ok else "failed",
                    duration_ms=elapsed,
                    actual_result=f"HTTP {log.get('status_code', '-')}",
                    error_message=err,
                    step_logs=[log],
                    metrics_json={"case_version": case.version},
                )
            elif case.case_type == "scenario" and case.scenario_id:
                sc = db.scalar(
                    select(BusinessScenario).where(
                        BusinessScenario.id == case.scenario_id,
                        BusinessScenario.project_id == project_id,
                        BusinessScenario.deleted_at.is_(None),
                    )
                )
                if sc is None:
                    ExecutionService.add_result(
                        db,
                        run=run,
                        case_id=case.id,
                        case_title=case.title,
                        status="failed",
                        error_message="关联业务场景不存在",
                    )
                else:
                    ScenarioService.run_scenario_into_run(
                        db,
                        project_id=project_id,
                        sc=sc,
                        run=run,
                        base_url=base_url,
                        env_headers=env_headers,
                        initial_vars=ctx,
                        timeout_seconds=body.timeout_seconds,
                        max_retries=body.max_retries,
                    )
            else:
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_id=case.id,
                    case_title=case.title,
                    status="passed",
                    duration_ms=1,
                    actual_result="手工/脚本用例已记录执行",
                    metrics_json={"case_version": case.version},
                )

        for sc in scenarios:
            ScenarioService.run_scenario_into_run(
                db,
                project_id=project_id,
                sc=sc,
                run=run,
                base_url=base_url,
                env_headers=env_headers,
                initial_vars=base_vars,
                timeout_seconds=body.timeout_seconds,
                max_retries=body.max_retries,
            )

        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "execution_mode": body.execution_mode or "serial",
                "max_concurrency": body.max_concurrency or 4,
                **(summary_extra or {}),
            },
        )
        ExecutionService.finish_job(db, job, status="succeeded" if run.failed_count == 0 else "failed")
        if body.generate_report:
            db.add(
                Report(
                    project_id=project_id,
                    run_id=run.id,
                    report_type="plan" if plan_id else "api",
                    title=f"测试报告：{run.name}",
                    summary_json={
                        **run.summary_json,
                        "total": run.total_count,
                        "passed": run.passed_count,
                        "failed": run.failed_count,
                    },
                    created_by=user_id,
                )
            )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def execute_plan(
        db: Session, auth: AuthContext, project_id: int, plan_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = db.scalar(
            select(TestPlan).where(
                TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
            )
        )
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        items = db.scalars(
            select(TestPlanItem).where(TestPlanItem.plan_id == plan_id).order_by(TestPlanItem.sort_order.asc())
        ).all()
        scope_ids = [it.scope_id for it in items if it.scope_id]
        suite_ids = [it.suite_id for it in items if it.suite_id]
        case_ids = [it.case_id for it in items if it.case_id]
        scenario_ids = [it.scenario_id for it in items if it.scenario_id]

        cases_map: dict[int, TestCase] = {}
        if scope_ids:
            for c in db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.scope_id.in_(scope_ids),
                    TestCase.deleted_at.is_(None),
                    TestCase.archived_at.is_(None),
                )
            ).all():
                cases_map[c.id] = c
        if suite_ids:
            for c in db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.suite_id.in_(suite_ids),
                    TestCase.deleted_at.is_(None),
                    TestCase.archived_at.is_(None),
                )
            ).all():
                cases_map[c.id] = c
        if case_ids:
            for c in db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.id.in_(case_ids),
                    TestCase.deleted_at.is_(None),
                )
            ).all():
                cases_map[c.id] = c

        scenarios: list[BusinessScenario] = []
        if scenario_ids:
            scenarios = list(
                db.scalars(
                    select(BusinessScenario).where(
                        BusinessScenario.project_id == project_id,
                        BusinessScenario.id.in_(scenario_ids),
                        BusinessScenario.deleted_at.is_(None),
                    )
                ).all()
            )

        merged_vars = {**(plan.execution_params or {}), **(body.variables or {})}
        eff_body = body.model_copy(
            update={
                "environment_id": body.environment_id or plan.environment_id,
                "variables": merged_vars,
                "execution_mode": body.execution_mode or plan.execution_mode,
                "max_concurrency": body.max_concurrency or plan.max_concurrency,
            }
        )
        return PlanService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"计划执行：{plan.name} (v{plan.version})",
            run_type="api",
            cases=list(cases_map.values()),
            scenarios=scenarios,
            body=eff_body,
            plan_id=plan.id,
            summary_extra={"plan_version": plan.version, "version_name": plan.version_name},
        )

    @staticmethod
    def rerun_failed_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        plan_id: int,
        source_run_id: int,
        body: ExecuteRequest,
    ) -> TestRunOut:
        """从指定历史执行记录中提取失败用例并发起重跑。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = db.scalar(
            select(TestPlan).where(
                TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
            )
        )
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        source_run = db.scalar(
            select(TestRun).where(
                TestRun.id == source_run_id,
                TestRun.project_id == project_id,
                TestRun.plan_id == plan_id,
            )
        )
        if source_run is None:
            raise AppError(404, "RUN_NOT_FOUND", "源测试运行记录不存在")

        failed_case_ids = list(
            dict.fromkeys(
                r.case_id
                for r in db.scalars(
                    select(TestResult).where(
                        TestResult.run_id == source_run_id,
                        TestResult.status.in_(["failed", "error"]),
                        TestResult.case_id.is_not(None),
                    )
                ).all()
                if r.case_id is not None
            )
        )
        if not failed_case_ids:
            raise AppError(400, "NO_FAILED_CASES_TO_RERUN", "源运行记录中没有可重跑的失败用例")

        cases = list(
            db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.id.in_(failed_case_ids),
                    TestCase.deleted_at.is_(None),
                )
            ).all()
        )
        merged_vars = {**(plan.execution_params or {}), **(body.variables or {})}
        eff_body = body.model_copy(
            update={
                "environment_id": body.environment_id or source_run.environment_id or plan.environment_id,
                "variables": merged_vars,
                "execution_mode": body.execution_mode or plan.execution_mode,
                "max_concurrency": body.max_concurrency or plan.max_concurrency,
            }
        )
        return PlanService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"失败重跑：{plan.name} (源运行 #{source_run_id})",
            run_type="api",
            cases=cases,
            scenarios=[],
            body=eff_body,
            plan_id=plan.id,
            summary_extra={"rerun_of_run_id": source_run_id, "plan_version": plan.version},
        )
