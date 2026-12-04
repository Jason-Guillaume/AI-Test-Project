"""用例/场景集合的统一同步执行与报告汇总（供目录执行复用；用例直接运行见 case_run_service）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.test_management.models import BusinessScenario, TestCase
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
            "手工用例未自动执行，请通过用例直接运行登记实际结果"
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
    user_id: int,
) -> None:
    db.add(
        Report(
            project_id=project_id,
            run_id=run.id,
            report_type="api",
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


class CollectionExecutorService:
    """用例与业务场景集合同步执行服务。"""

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
        suite_id: int | None = None,
        summary_extra: dict[str, Any] | None = None,
    ) -> TestRunOut:
        """统一执行用例与业务场景集合，严格接入 ExecutionService（Job/TestRun/TestResult）。"""
        payload = {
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
            user_id=user_id, job_id=job.id, suite_id=suite_id, environment_id=body.environment_id,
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
            _create_execution_report(db, project_id=project_id, run=run, user_id=user_id)
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
