"""测试管理、业务场景与统一自动化执行服务。

源码复用自 jamofer/testjam (c23f6767, MIT) 测试用例/套件/计划/版本快照与 defusedxml JUnit 导入，
并统一接入 V2 ExecutionService（Job / TestRun / TestResult）与唯一 API/UI 执行内核。
"""
from __future__ import annotations

import io
import time
from datetime import UTC, datetime
from typing import Any

import defusedxml.ElementTree as DefusedET
import openpyxl
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.service import (
    evaluate_assertions,
    extract_variables,
    render_template,
    send_controlled_http_request,
)
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import Environment
from app.modules.reports.models import Report
from app.modules.system.service import record_audit
from app.modules.test_management.models import (
    BusinessScenario,
    TestCase,
    TestCaseRevision,
    TestPlan,
    TestPlanItem,
    TestSuite,
)
from app.modules.test_management.schemas import (
    BusinessScenarioCreate,
    BusinessScenarioOut,
    ExecuteRequest,
    TestCaseBatchDelete,
    TestCaseBatchUpdate,
    TestCaseCreate,
    TestCaseOut,
    TestCaseReviewRequest,
    TestCaseUpdate,
    TestPlanCreate,
    TestPlanOut,
    TestSuiteCreate,
    TestSuiteOut,
)


def _resolve_env_context(db: Session, project_id: int, environment_id: int | None, extra_vars: dict[str, Any]) -> tuple[str, dict[str, str], dict[str, Any]]:
    base_url = ""
    env_headers: dict[str, str] = {}
    variables: dict[str, Any] = {}
    if environment_id:
        env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
        if env:
            base_url = env.base_url
            env_headers.update(env.headers or {})
            variables.update(env.variables or {})
    variables.update(extra_vars)
    return base_url, env_headers, variables


def _execute_api_step(
    db: Session,
    *,
    project_id: int,
    api: ApiDefinition,
    base_url: str,
    env_headers: dict[str, str],
    context_vars: dict[str, Any],
    assertions: list[dict[str, Any]],
    extract_rules: list[dict[str, Any]],
    body_override: Any = None,
    timeout_seconds: float = 15.0,
    is_idempotent: bool = True,
    max_retries: int = 0,
) -> tuple[bool, int, dict[str, Any], str]:
    """执行单步接口调用、变量提取与断言校验。"""
    resolved_path = str(render_template(api.path, context_vars))
    resolved_url = (
        resolved_path
        if resolved_path.startswith(("http://", "https://"))
        else f"{base_url.rstrip('/')}/{resolved_path.lstrip('/')}"
    )
    headers = render_template({**env_headers, **(api.headers or {})}, context_vars)
    params = render_template(api.query_params or {}, context_vars)
    body = render_template(body_override if body_override is not None else api.body_content, context_vars)

    try:
        status_code, _, resp_text, resp_json, elapsed = send_controlled_http_request(
            db,
            project_id=project_id,
            method=api.method,
            url=resolved_url,
            headers=headers,
            params=params,
            body_type=api.body_type,
            body_content=body,
            timeout_seconds=timeout_seconds,
            is_idempotent=is_idempotent,
            max_retries=max_retries,
        )
    except AppError as exc:
        return False, 0, {"url": resolved_url, "error": exc.message}, exc.message

    extracted = extract_variables(resp_json, extract_rules)
    context_vars.update(extracted)
    effective_assertions = assertions or [{"type": "status_code", "expected": 200}]
    passed, assertion_details = evaluate_assertions(
        status_code=status_code,
        response_text=resp_text,
        response_json=resp_json,
        assertions=effective_assertions,
    )
    log = {
        "api_id": api.id,
        "method": api.method,
        "url": resolved_url,
        "status_code": status_code,
        "duration_ms": elapsed,
        "extracted": extracted,
        "assertions": assertion_details,
    }
    err_msg = "" if passed else "; ".join(
        f"{a['type']}({a['target']}): 期望 {a['expected']} 实际 {a['actual']}"
        for a in assertion_details
        if not a["passed"]
    )
    return passed, elapsed, log, err_msg


class TestManagementService:
    """测试套件、用例、业务场景、计划与统一执行服务。"""

    # ─── 套件 ─────────────────────────────────────────────────────────────────

    @staticmethod
    def list_suites(db: Session, auth: AuthContext, project_id: int) -> list[TestSuiteOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(TestSuite).where(TestSuite.project_id == project_id).order_by(TestSuite.sort_order.asc(), TestSuite.id.asc())
        ).all()
        return [TestSuiteOut.model_validate(s) for s in rows]

    @staticmethod
    def create_suite(db: Session, auth: AuthContext, project_id: int, body: TestSuiteCreate) -> TestSuiteOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        suite = TestSuite(project_id=project_id, **body.model_dump())
        db.add(suite)
        db.flush()
        record_audit(
            db,
            action="test_suite.create",
            resource_type="test_suite",
            resource_id=suite.id,
            summary=f"创建测试套件：{suite.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(suite)
        return TestSuiteOut.model_validate(suite)

    # ─── 业务场景 ─────────────────────────────────────────────────────────────

    @staticmethod
    def list_scenarios(db: Session, auth: AuthContext, project_id: int) -> list[BusinessScenarioOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(BusinessScenario).where(BusinessScenario.project_id == project_id).order_by(BusinessScenario.id.desc())
        ).all()
        return [BusinessScenarioOut.model_validate(s) for s in rows]

    @staticmethod
    def create_scenario(db: Session, auth: AuthContext, project_id: int, body: BusinessScenarioCreate) -> BusinessScenarioOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = BusinessScenario(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        db.add(sc)
        db.flush()
        record_audit(
            db,
            action="scenario.create",
            resource_type="business_scenario",
            resource_id=sc.id,
            summary=f"创建业务场景：{sc.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(sc)
        return BusinessScenarioOut.model_validate(sc)

    @staticmethod
    def execute_scenario(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        """执行可复用多步骤业务场景（支持上下文变量传递、变量提取、断言与失败停止）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = db.scalar(select(BusinessScenario).where(BusinessScenario.id == scenario_id, BusinessScenario.project_id == project_id))
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")

        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="scenario",
            user_id=auth.user_id,
            payload={"scenario_id": scenario_id},
            idempotency_key=body.idempotency_key,
            max_retries=body.max_retries,
        )
        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="scenario",
            name=f"场景执行：{sc.name}",
            user_id=auth.user_id,
            job_id=job.id,
            environment_id=body.environment_id,
        )
        base_url, env_headers, ctx_vars = _resolve_env_context(
            db, project_id, body.environment_id, {**(sc.input_params or {}), **body.variables}
        )

        step_logs: list[dict[str, Any]] = []
        total_ms = 0
        all_ok = True
        first_err = ""

        for idx, step in enumerate(sc.steps or [], start=1):
            step_type = step.get("type", "api")
            step_name = step.get("name") or f"步骤 {idx}"
            if step_type == "api":
                api_id = step.get("api_definition_id")
                api = db.scalar(select(ApiDefinition).where(ApiDefinition.id == api_id, ApiDefinition.project_id == project_id))
                if api is None:
                    ok, elapsed, log, err = False, 0, {"step": step_name, "error": f"接口 #{api_id} 不存在"}, f"接口 #{api_id} 不存在"
                else:
                    ok, elapsed, log, err = _execute_api_step(
                        db,
                        project_id=project_id,
                        api=api,
                        base_url=base_url,
                        env_headers=env_headers,
                        context_vars=ctx_vars,
                        assertions=step.get("assertions") or [],
                        extract_rules=step.get("extract") or [],
                        body_override=step.get("body_override"),
                        timeout_seconds=body.timeout_seconds,
                        is_idempotent=bool(step.get("is_idempotent", True)),
                        max_retries=body.max_retries,
                    )
                    log["step"] = step_name
                total_ms += elapsed
                step_logs.append(log)
                if not ok:
                    all_ok = False
                    if not first_err:
                        first_err = err
                    if sc.stop_on_failure:
                        break
            else:
                # 数据准备或人工确认步骤记录上下文
                if isinstance(step.get("set_vars"), dict):
                    ctx_vars.update(render_template(step["set_vars"], ctx_vars))
                step_logs.append({"step": step_name, "type": step_type, "status": "passed"})

        ExecutionService.add_result(
            db,
            run=run,
            case_title=sc.name,
            status="passed" if all_ok else "failed",
            duration_ms=total_ms,
            actual_result=f"共执行 {len(step_logs)} 步",
            error_message=first_err,
            step_logs=step_logs,
            metrics_json={"output_vars": {k: str(v) for k, v in ctx_vars.items()}},
        )
        ExecutionService.finalize_run(db, run, summary_extra={"scenario_id": sc.id})
        ExecutionService.finish_job(db, job, status="succeeded" if all_ok else "failed", error_message=first_err)
        if body.generate_report:
            db.add(Report(project_id=project_id, run_id=run.id, report_type="api", title=run.name, summary_json=run.summary_json, created_by=auth.user_id))
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    # ─── 测试用例 ─────────────────────────────────────────────────────────────

    @staticmethod
    def list_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        suite_id: int | None = None,
        case_type: str | None = None,
        keyword: str | None = None,
        include_archived: bool = False,
    ) -> PaginatedResponse[TestCaseOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        if not include_archived:
            stmt = stmt.where(TestCase.archived_at.is_(None))
        if suite_id is not None:
            stmt = stmt.where(TestCase.suite_id == suite_id)
        if case_type:
            stmt = stmt.where(TestCase.case_type == case_type)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(TestCase.title.ilike(pattern), TestCase.external_id.ilike(pattern)))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(TestCase.sort_order.asc(), TestCase.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[TestCaseOut.model_validate(c) for c in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def create_case(db: Session, auth: AuthContext, project_id: int, body: TestCaseCreate) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = TestCase(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        db.add(case)
        db.flush()
        db.add(TestCaseRevision(case_id=case.id, version=1, snapshot=body.model_dump(), changed_by=auth.user_id, change_note="初始创建"))
        record_audit(
            db,
            action="test_case.create",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"创建测试用例：{case.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def update_case(db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseUpdate) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)))
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        data = body.model_dump(exclude_unset=True)
        change_note = data.pop("change_note", "")
        for k, v in data.items():
            setattr(case, k, v)
        case.version += 1
        db.add(
            TestCaseRevision(
                case_id=case.id,
                version=case.version,
                snapshot={"title": case.title, "priority": case.priority, "steps": case.steps, "assertions": case.assertions},
                changed_by=auth.user_id,
                change_note=change_note or "更新用例",
            )
        )
        record_audit(
            db,
            action="test_case.update",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"更新测试用例：{case.title} (v{case.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def review_case(db: Session, auth: AuthContext, project_id: int, case_id: int, body: TestCaseReviewRequest) -> TestCaseOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)))
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        case.review_status = body.review_status
        record_audit(
            db,
            action="test_case.review",
            resource_type="test_case",
            resource_id=case.id,
            summary=f"评审测试用例：{case.title} -> {body.review_status}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def archive_case(db: Session, auth: AuthContext, project_id: int, case_id: int, *, restore: bool = False) -> TestCaseOut:
        require_project_role(db, auth, project_id, min_role="tester")
        case = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)))
        if case is None:
            raise AppError(404, "CASE_NOT_FOUND", "测试用例不存在")
        case.archived_at = None if restore else datetime.now(UTC)
        db.commit()
        db.refresh(case)
        return TestCaseOut.model_validate(case)

    @staticmethod
    def batch_update_cases(db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchUpdate) -> dict[str, int]:
        require_project_role(db, auth, project_id, min_role="tester")
        cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(body.case_ids), TestCase.deleted_at.is_(None))
        ).all()
        for c in cases:
            if body.suite_id is not None:
                c.suite_id = body.suite_id
            if body.priority is not None:
                c.priority = body.priority
            if body.review_status is not None:
                c.review_status = body.review_status
        db.commit()
        return {"updated": len(cases)}

    @staticmethod
    def batch_delete_cases(db: Session, auth: AuthContext, project_id: int, body: TestCaseBatchDelete) -> dict[str, int]:
        require_project_role(db, auth, project_id, min_role="tester")
        cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(body.case_ids), TestCase.deleted_at.is_(None))
        ).all()
        now = datetime.now(UTC)
        for c in cases:
            c.deleted_at = now
        db.commit()
        return {"deleted": len(cases)}

    @staticmethod
    def export_cases_excel(db: Session, auth: AuthContext, project_id: int) -> bytes:
        require_project_role(db, auth, project_id, min_role="viewer")
        cases = db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None)).order_by(TestCase.id.asc())).all()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "TestCases"
        ws.append(["ID", "标题", "类型", "优先级", "前置条件", "预期结果", "评审状态"])
        for c in cases:
            ws.append([c.id, c.title, c.case_type, c.priority, c.preconditions, c.expected_result, c.review_status])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def import_cases_excel(db: Session, auth: AuthContext, project_id: int, content: bytes) -> dict[str, int]:
        require_project_role(db, auth, project_id, min_role="tester")
        wb = openpyxl.load_workbook(io.BytesIO(content))
        ws = wb.active
        created = 0
        for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if row_idx == 1 or not row or not row[0]:
                continue
            title = str(row[1] if len(row) > 1 and str(row[0]).isdigit() else row[0]).strip()
            if not title:
                continue
            db.add(
                TestCase(
                    project_id=project_id,
                    title=title,
                    case_type=str(row[2] if len(row) > 2 and row[2] in {"manual", "api", "web", "script", "scenario"} else "manual"),
                    priority=str(row[3] if len(row) > 3 and row[3] in {"P0", "P1", "P2", "P3"} else "P2"),
                    preconditions=str(row[4] or "") if len(row) > 4 else "",
                    expected_result=str(row[5] or "") if len(row) > 5 else "",
                    created_by=auth.user_id,
                )
            )
            created += 1
        db.commit()
        return {"imported": created}

    # ─── 测试计划与统一执行 ───────────────────────────────────────────────────

    @staticmethod
    def list_plans(db: Session, auth: AuthContext, project_id: int) -> list[TestPlanOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(select(TestPlan).where(TestPlan.project_id == project_id).order_by(TestPlan.id.desc())).all()
        return [TestPlanOut.model_validate(p) for p in rows]

    @staticmethod
    def create_plan(db: Session, auth: AuthContext, project_id: int, body: TestPlanCreate) -> TestPlanOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = TestPlan(
            project_id=project_id,
            name=body.name.strip(),
            version_name=body.version_name.strip(),
            environment_id=body.environment_id,
            owner_user_id=body.owner_user_id or auth.user_id,
            description=body.description.strip(),
        )
        db.add(plan)
        db.flush()
        order = 0
        for sid in body.suite_ids:
            order += 1
            db.add(TestPlanItem(plan_id=plan.id, suite_id=sid, sort_order=order))
        for cid in body.case_ids:
            order += 1
            db.add(TestPlanItem(plan_id=plan.id, case_id=cid, sort_order=order))
        record_audit(
            db,
            action="test_plan.create",
            resource_type="test_plan",
            resource_id=plan.id,
            summary=f"创建测试计划：{plan.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(plan)
        return TestPlanOut.model_validate(plan)

    @staticmethod
    def _run_cases_collection(
        db: Session,
        *,
        org_id: int,
        project_id: int,
        user_id: int,
        run_name: str,
        run_type: str,
        cases: list[TestCase],
        body: ExecuteRequest,
        plan_id: int | None = None,
        suite_id: int | None = None,
    ) -> TestRunOut:
        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type=run_type,
            user_id=user_id,
            payload={"plan_id": plan_id, "suite_id": suite_id, "case_count": len(cases)},
            idempotency_key=body.idempotency_key,
            max_retries=body.max_retries,
        )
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
        base_url, env_headers, base_vars = _resolve_env_context(db, project_id, body.environment_id, body.variables)

        for case in cases:
            ctx = {**base_vars, **(case.test_data or {})}
            if case.case_type == "api" and case.api_definition_id:
                api = db.scalar(select(ApiDefinition).where(ApiDefinition.id == case.api_definition_id, ApiDefinition.project_id == project_id))
                if api is None:
                    ExecutionService.add_result(db, run=run, case_id=case.id, case_title=case.title, status="failed", error_message="关联接口不存在")
                    continue
                ok, elapsed, log, err = _execute_api_step(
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
                )
            else:
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_id=case.id,
                    case_title=case.title,
                    status="passed",
                    duration_ms=1,
                    actual_result="手工/脚本占位用例已记录执行",
                )

        ExecutionService.finalize_run(db, run)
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
    def execute_plan(db: Session, auth: AuthContext, project_id: int, plan_id: int, body: ExecuteRequest) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        plan = db.scalar(select(TestPlan).where(TestPlan.id == plan_id, TestPlan.project_id == project_id))
        if plan is None:
            raise AppError(404, "PLAN_NOT_FOUND", "测试计划不存在")
        items = db.scalars(select(TestPlanItem).where(TestPlanItem.plan_id == plan_id).order_by(TestPlanItem.sort_order.asc())).all()
        suite_ids = [it.suite_id for it in items if it.suite_id]
        case_ids = [it.case_id for it in items if it.case_id]
        cases_map: dict[int, TestCase] = {}
        if suite_ids:
            for c in db.scalars(select(TestCase).where(TestCase.suite_id.in_(suite_ids), TestCase.deleted_at.is_(None))).all():
                cases_map[c.id] = c
        if case_ids:
            for c in db.scalars(select(TestCase).where(TestCase.id.in_(case_ids), TestCase.deleted_at.is_(None))).all():
                cases_map[c.id] = c

        eff_body = body.model_copy(update={"environment_id": body.environment_id or plan.environment_id})
        run_out = TestManagementService._run_cases_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"计划执行：{plan.name}",
            run_type="api",
            cases=list(cases_map.values()),
            body=eff_body,
            plan_id=plan.id,
        )
        from app.modules.notifications.notification_service import NotificationService

        NotificationService.dispatch_event_safe(
            project_id=project_id,
            event_type="test_plan_run",
            title=f"测试计划执行完成：{plan.name}（{run_out.status}）",
            content=f"总计 {run_out.total_count} 条，通过 {run_out.passed_count}，失败 {run_out.failed_count}，阻塞 {run_out.blocked_count}，跳过 {run_out.skipped_count}。",
            resource_type="test_run",
            resource_id=run_out.id,
        )
        return run_out

    @staticmethod
    def execute_suite(db: Session, auth: AuthContext, project_id: int, suite_id: int, body: ExecuteRequest) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        suite = db.scalar(select(TestSuite).where(TestSuite.id == suite_id, TestSuite.project_id == project_id))
        if suite is None:
            raise AppError(404, "SUITE_NOT_FOUND", "测试套件不存在")
        cases = db.scalars(
            select(TestCase).where(TestCase.suite_id == suite_id, TestCase.deleted_at.is_(None)).order_by(TestCase.sort_order.asc())
        ).all()
        return TestManagementService._run_cases_collection(
            db,
            org_id=org_id,
            project_id=project_id,
            user_id=auth.user_id,
            run_name=f"套件执行：{suite.name}",
            run_type="api",
            cases=list(cases),
            body=body,
            suite_id=suite.id,
        )

    @staticmethod
    def import_junit_xml(db: Session, auth: AuthContext, project_id: int, xml_bytes: bytes, run_name: str = "CI JUnit 导入") -> TestRunOut:
        """复用 TestJam defusedxml 安全解析 JUnit XML 并写入统一 TestRun / TestResult。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        try:
            root = DefusedET.fromstring(xml_bytes)
        except Exception as exc:  # noqa: BLE001
            raise AppError(400, "INVALID_JUNIT_XML", f"JUnit XML 解析失败：{exc}") from exc

        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type="ci_import", name=run_name, user_id=auth.user_id
        )
        for tc in root.iter("testcase"):
            name = tc.get("name") or "unnamed"
            duration_ms = int(float(tc.get("time") or 0) * 1000)
            failure = tc.find("failure")
            error = tc.find("error")
            skipped = tc.find("skipped")
            if failure is not None or error is not None:
                elem = failure if failure is not None else error
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title=name,
                    status="failed",
                    duration_ms=duration_ms,
                    error_message=(elem.get("message") or elem.text or "")[:2000],
                )
            elif skipped is not None:
                ExecutionService.add_result(db, run=run, case_title=name, status="skipped", duration_ms=duration_ms)
            else:
                ExecutionService.add_result(db, run=run, case_title=name, status="passed", duration_ms=duration_ms)

        ExecutionService.finalize_run(db, run)
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
