"""测试计划集合执行、失败重跑与报告汇总服务。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestPlan,
    TestPlanItem,
)
from app.modules.test_management.schemas.suites_plans import ExecuteRequest
from app.modules.test_management.services.common import execute_api_step, resolve_env_context
from app.modules.test_management.services.scenario_service import ScenarioService


def _execute_api_case(
    db: Session,
    *,
    project_id: int,
    run: TestRun,
    case: TestCase,
    base_url: str,
    env_headers: dict[str, str],
    ctx: dict[str, Any],
    body: ExecuteRequest,
) -> None:
    api = db.scalar(
        select(ApiDefinition).where(
            ApiDefinition.id == case.api_definition_id,
            ApiDefinition.project_id == project_id,
            ApiDefinition.deleted_at.is_(None),
        )
    )
    if api is None:
        ExecutionService.add_result(
            db, run=run, case_id=case.id, case_title=case.title, status="failed", error_message="关联接口不存在"
        )
        return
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


def _execute_scenario_case(
    db: Session,
    *,
    project_id: int,
    run: TestRun,
    case: TestCase,
    base_url: str,
    env_headers: dict[str, str],
    ctx: dict[str, Any],
    body: ExecuteRequest,
) -> None:
    sc = db.scalar(
        select(BusinessScenario).where(
            BusinessScenario.id == case.scenario_id,
            BusinessScenario.project_id == project_id,
            BusinessScenario.deleted_at.is_(None),
        )
    )
    if sc is None:
        ExecutionService.add_result(
            db, run=run, case_id=case.id, case_title=case.title, status="failed", error_message="关联业务场景不存在"
        )
        return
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


def _execute_single_case(
    db: Session,
    *,
    project_id: int,
    run: TestRun,
    case: TestCase,
    base_url: str,
    env_headers: dict[str, str],
    base_vars: dict[str, Any],
    body: ExecuteRequest,
) -> None:
    ctx = {**base_vars, **(case.test_data or {})}
    if case.case_type == "api" and case.api_definition_id:
        _execute_api_case(
            db, project_id=project_id, run=run, case=case,
            base_url=base_url, env_headers=env_headers, ctx=ctx, body=body,
        )
    elif case.case_type == "scenario" and case.scenario_id:
        _execute_scenario_case(
            db, project_id=project_id, run=run, case=case,
            base_url=base_url, env_headers=env_headers, ctx=ctx, body=body,
        )
    else:
        reason = (
            "手工用例未在自动计划中执行，请由测试人员手工记录实际结果"
            if case.case_type == "manual"
            else f"{case.case_type} 用例未绑定可执行目标，未实际执行，请改用对应受控执行器运行"
        )
        ExecutionService.add_result(
            db,
            run=run,
            case_id=case.id,
            case_title=case.title,
            status="unexecuted",
            duration_ms=0,
            actual_result=reason,
            metrics_json={"case_version": case.version, "case_type": case.case_type, "executed": False},
        )


def _create_execution_report(
    db: Session,
    *,
    project_id: int,
    run: TestRun,
    plan_id: int | None,
    user_id: int,
) -> None:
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


def _collect_plan_targets(
    db: Session, project_id: int, plan_id: int
) -> tuple[list[TestCase], list[BusinessScenario]]:
    items = db.scalars(
        select(TestPlanItem).where(TestPlanItem.plan_id == plan_id).order_by(TestPlanItem.sort_order.asc())
    ).all()
    scope_ids = [it.scope_id for it in items if it.scope_id]
    suite_ids = [it.suite_id for it in items if it.suite_id]
    case_ids = [it.case_id for it in items if it.case_id]
    scenario_ids = [it.scenario_id for it in items if it.scenario_id]

    cases_map: dict[int, TestCase] = {}
    case_queries = [
        (scope_ids, TestCase.scope_id, True),
        (suite_ids, TestCase.suite_id, True),
        (case_ids, TestCase.id, False),
    ]
    for ids, column, exclude_archived in case_queries:
        if not ids:
            continue
        stmt = select(TestCase).where(
            TestCase.project_id == project_id, column.in_(ids), TestCase.deleted_at.is_(None)
        )
        if exclude_archived:
            stmt = stmt.where(TestCase.archived_at.is_(None))
        for c in db.scalars(stmt).all():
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
    return list(cases_map.values()), scenarios


def _load_plan_or_404(db: Session, project_id: int, plan_id: int) -> TestPlan:
    plan = db.scalar(
        select(TestPlan).where(
            TestPlan.id == plan_id, TestPlan.project_id == project_id, TestPlan.deleted_at.is_(None)
        )
    )
    if plan is None:
        raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
    return plan


def _merge_plan_request(plan: TestPlan, body: ExecuteRequest, *, fallback_env_id: int | None = None) -> ExecuteRequest:
    return body.model_copy(
        update={
            "environment_id": body.environment_id or fallback_env_id or plan.environment_id,
            "variables": {**(plan.execution_params or {}), **(body.variables or {})},
            "execution_mode": body.execution_mode or plan.execution_mode,
            "max_concurrency": body.max_concurrency or plan.max_concurrency,
        }
    )


class PlanExecutorService:
    """测试计划集合执行、失败重跑与报告汇总服务。"""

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
            db, org_id=org_id, project_id=project_id, job_type=run_type, user_id=user_id,
            payload=payload, idempotency_key=body.idempotency_key, max_retries=body.max_retries,
        )
        if body.idempotency_key:
            existing_run = db.scalar(select(TestRun).where(TestRun.job_id == job.id))
            if existing_run is not None:
                return TestRunOut.model_validate(existing_run)

        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type=run_type, name=run_name,
            user_id=user_id, job_id=job.id, plan_id=plan_id, suite_id=suite_id, environment_id=body.environment_id,
        )
        base_url, env_headers, base_vars = resolve_env_context(db, project_id, body.environment_id, body.variables)

        for case in cases:
            _execute_single_case(
                db, project_id=project_id, run=run, case=case,
                base_url=base_url, env_headers=env_headers, base_vars=base_vars, body=body,
            )
        for sc in scenarios:
            ScenarioService.run_scenario_into_run(
                db, project_id=project_id, sc=sc, run=run,
                base_url=base_url, env_headers=env_headers, initial_vars=base_vars,
                timeout_seconds=body.timeout_seconds, max_retries=body.max_retries,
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
            _create_execution_report(db, project_id=project_id, run=run, plan_id=plan_id, user_id=user_id)
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def execute_plan(
        db: Session, auth: AuthContext, project_id: int, plan_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = _load_plan_or_404(db, project_id, plan_id)
        cases, scenarios = _collect_plan_targets(db, project_id, plan_id)
        return PlanExecutorService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"计划执行：{plan.name} (v{plan.version})",
            run_type="api",
            cases=cases,
            scenarios=scenarios,
            body=_merge_plan_request(plan, body),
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
        plan = _load_plan_or_404(db, project_id, plan_id)
        source_run = db.scalar(
            select(TestRun).where(
                TestRun.id == source_run_id, TestRun.project_id == project_id, TestRun.plan_id == plan_id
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
        return PlanExecutorService.run_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"失败重跑：{plan.name} (源运行 #{source_run_id})",
            run_type="api",
            cases=cases,
            scenarios=[],
            body=_merge_plan_request(plan, body, fallback_env_id=source_run.environment_id),
            plan_id=plan.id,
            summary_extra={"rerun_of_run_id": source_run_id, "plan_version": plan.version},
        )
