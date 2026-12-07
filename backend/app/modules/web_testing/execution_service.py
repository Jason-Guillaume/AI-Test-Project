"""Web UI 步骤执行编排、结果持久化与运行取消控制。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.service import render_template
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase
from app.modules.web_testing.asset_service import (
    build_variables,
    check_web_target_authorized,
    expand_common_actions,
    load_auth_storage_state,
    upsert_auth_profile,
)
from app.modules.web_testing.browser_runtime import (
    WebExecutionOutcome,
    request_cancel_run,
    run_browser_session,
)
from app.modules.web_testing.models import WebPageObject


@dataclass
class _PreparedExecution:
    run_title: str
    start_url: str
    rendered_steps: list[dict[str, Any]]
    authorized_endpoints: set[tuple[str, str, int]]
    env_headers: dict[str, str]
    storage_state: dict[str, Any] | None
    page_objects_map: dict[str, dict[str, Any]]


def _resolve_case_context(
    db: Session,
    project_id: int,
    *,
    case_id: int | None,
    name: str,
    steps: list[dict[str, Any]] | None,
    test_data: dict[str, Any] | None,
    allow_draft_debug: bool,
) -> tuple[str, list[dict[str, Any]], dict[str, Any], int | None]:
    merged_data = dict(test_data or {})
    raw_steps = list(steps or [])
    run_title = name.strip()
    case_version: int | None = None
    if case_id is not None:
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id,
                TestCase.project_id == project_id,
                TestCase.deleted_at.is_(None),
            )
        )
        if case is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", "关联 Web 测试用例不存在")
        if case.case_type != "web":
            raise AppError(400, "INVALID_CASE_TYPE", "仅支持执行 case_type=web 的测试用例")
        if case.review_status != "approved" and not allow_draft_debug:
            raise AppError(403, "DRAFT_CASE_NOT_APPROVED", "草稿用例未经人工审核通过，禁止作为正式用例执行")
        run_title = run_title or case.title
        case_version = case.version
        merged_data = {**(case.test_data or {}), **merged_data}
        if not raw_steps:
            raw_steps = list(case.steps or [])
    return run_title or "Web UI 执行", raw_steps, merged_data, case_version


def _prepare_execution(
    db: Session,
    project_id: int,
    *,
    run_title: str,
    start_url: str,
    raw_steps: list[dict[str, Any]],
    merged_data: dict[str, Any],
    environment_id: int | None,
    auth_profile_id: int | None,
) -> _PreparedExecution:
    base_url, env_headers, variables = build_variables(db, project_id, environment_id, merged_data)
    resolved_steps = expand_common_actions(db, project_id, raw_steps)
    rendered_steps = [render_template(st, variables) for st in resolved_steps]

    effective_start_url = str(render_template(start_url, variables)).strip()
    if not effective_start_url and rendered_steps and rendered_steps[0].get("action") == "navigate":
        effective_start_url = str(rendered_steps[0].get("value") or "").strip()
        rendered_steps = rendered_steps[1:]
    if effective_start_url.startswith("/") and base_url:
        effective_start_url = f"{base_url.rstrip('/')}/{effective_start_url.lstrip('/')}"
    if not effective_start_url:
        raise AppError(400, "MISSING_START_URL", "缺少有效的起始页面 URL")

    authorized_endpoints = check_web_target_authorized(db, project_id, effective_start_url)
    for st in rendered_steps:
        if st.get("action") == "navigate" and st.get("value"):
            nav_url = str(st["value"])
            if nav_url.startswith("/") and base_url:
                nav_url = f"{base_url.rstrip('/')}/{nav_url.lstrip('/')}"
                st["value"] = nav_url
            check_web_target_authorized(db, project_id, nav_url)

    storage_state = load_auth_storage_state(db, project_id, auth_profile_id)
    page_objects_map = {
        po.name: (po.locators or {})
        for po in db.scalars(select(WebPageObject).where(WebPageObject.project_id == project_id)).all()
    }
    return _PreparedExecution(
        run_title=run_title,
        start_url=effective_start_url,
        rendered_steps=rendered_steps,
        authorized_endpoints=authorized_endpoints,
        env_headers=env_headers,
        storage_state=storage_state,
        page_objects_map=page_objects_map,
    )


def _save_captured_auth_profile(
    db: Session,
    auth: AuthContext,
    org_id: int,
    project_id: int,
    *,
    outcome: WebExecutionOutcome,
    rendered_steps: list[dict[str, Any]],
    save_auth_profile_name: str | None,
) -> int | None:
    if outcome.captured_storage_state is None:
        return None
    target_name = save_auth_profile_name
    if not target_name:
        for st in rendered_steps:
            if st.get("action") == "save_auth_state" and st.get("auth_profile_name"):
                target_name = str(st["auth_profile_name"])
                break
    if not target_name:
        return None
    prof = upsert_auth_profile(
        db, auth, org_id, project_id, name=target_name, storage_state=outcome.captured_storage_state
    )
    return prof.id


def _save_execution_artifacts(
    db: Session, *, project_id: int, run_id: int, result_id: int, outcome: WebExecutionOutcome
) -> list[int]:
    artifact_ids: list[int] = []
    for art in outcome.artifacts:
        saved = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind=art.kind,
            filename=art.filename,
            content=art.content,
            content_type=art.content_type,
        )
        artifact_ids.append(saved.id)

    if outcome.console_errors or outcome.blocked_requests:
        diag_payload = {
            "console_errors": outcome.console_errors,
            "blocked_requests": outcome.blocked_requests,
            "final_url": outcome.final_url,
        }
        diag_bytes = json.dumps(diag_payload, ensure_ascii=False, indent=2).encode("utf-8")
        diag_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind="log",
            filename="browser_diagnostics.json",
            content=diag_bytes,
            content_type="application/json",
        )
        artifact_ids.append(diag_art.id)
    return artifact_ids


def _build_web_metrics(
    *, project_id: int, run_id: int, env_id: int | None, case_id: int | None, case_version: int | None,
    browser: str, outcome: WebExecutionOutcome, artifact_ids: list[int],
) -> dict[str, Any]:
    base = {
        "browser": browser, "final_url": outcome.final_url, "final_title": outcome.final_title,
        "console_error_count": len(outcome.console_errors), "blocked_request_count": len(outcome.blocked_requests),
        "resources_reclaimed": outcome.resources_reclaimed,
    }
    envelope = build_evidence_envelope(
        project_id=project_id, run_id=run_id, case_key=f"TC-{case_id}" if case_id else "",
        case_version=case_version, asset_type="web_case" if case_id else None, asset_id=case_id,
        asset_revision=str(case_version) if case_version is not None else "", coverage_role="full",
        environment_id=env_id, test_identity=f"web_case:{case_id}" if case_id else f"web_run:{run_id}",
        provenance="web_ui", evidence_scope="web_ui_case", artifact_ids=artifact_ids,
        extra={"browser": browser, "final_url": outcome.final_url},
    )
    return attach_evidence_envelope(base, envelope)


def _persist_execution_outcome(
    db: Session, auth: AuthContext, org_id: int, project_id: int, *,
    job: Job, run: TestRun, case_id: int | None, case_version: int | None, run_title: str,
    browser: str, rendered_steps: list[dict[str, Any]], save_auth_profile_name: str | None, outcome: WebExecutionOutcome,
) -> TestRunOut:
    saved_auth_id = _save_captured_auth_profile(
        db, auth, org_id, project_id, outcome=outcome, rendered_steps=rendered_steps,
        save_auth_profile_name=save_auth_profile_name,
    )
    result_status = "passed" if outcome.status == "passed" else ("blocked" if outcome.status == "cancelled" else "failed")
    res = ExecutionService.add_result(
        db, run=run, case_id=case_id, case_title=run_title, status=result_status, duration_ms=outcome.elapsed_ms,
        actual_result=f"浏览器={browser}，执行 {len(outcome.step_logs)} 步，状态={outcome.status}",
        error_message=outcome.error_message, step_logs=outcome.step_logs, metrics_json={},
    )
    artifact_ids = _save_execution_artifacts(db, project_id=project_id, run_id=run.id, result_id=res.id, outcome=outcome)
    res.metrics_json = _build_web_metrics(
        project_id=project_id, run_id=run.id, env_id=run.environment_id, case_id=case_id,
        case_version=case_version, browser=browser, outcome=outcome, artifact_ids=artifact_ids,
    )
    ExecutionService.finalize_run(
        db, run, summary_extra={
            "browser": browser, "artifact_ids": artifact_ids, "saved_auth_profile_id": saved_auth_id,
            "resources_reclaimed": outcome.resources_reclaimed, "blocked_requests_count": len(outcome.blocked_requests),
            "execution_outcome": outcome.status,
        },
    )
    if outcome.status == "cancelled":
        run.status = "cancelled"
    elif outcome.status == "timeout":
        run.status = "failed"
    job_status = {"passed": "succeeded", "cancelled": "cancelled", "timeout": "timeout"}.get(outcome.status, "failed")
    ExecutionService.finish_job(db, job, status=job_status, error_message=outcome.error_message)
    db.add(Report(project_id=project_id, run_id=run.id, report_type="ui", title=run.name, summary_json=run.summary_json, created_by=auth.user_id))
    db.commit()
    db.refresh(run)
    return TestRunOut.model_validate(run)


def _create_web_job_and_run(
    db: Session,
    auth: AuthContext,
    *,
    org_id: int,
    project_id: int,
    plan: _PreparedExecution,
    browser: str,
    case_id: int | None,
    environment_id: int | None,
    max_duration_seconds: int,
) -> tuple[Job, TestRun]:
    job = ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="web",
        user_id=auth.user_id,
        payload={"start_url": plan.start_url, "browser": browser, "case_id": case_id},
        timeout_seconds=max_duration_seconds,
    )
    run = ExecutionService.create_run(
        db,
        org_id=org_id,
        project_id=project_id,
        run_type="web",
        name=f"Web UI：{plan.run_title}",
        user_id=auth.user_id,
        job_id=job.id,
        environment_id=environment_id,
    )
    db.commit()
    return job, run


def execute_web_steps(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    name: str = "",
    start_url: str = "",
    steps: list[dict[str, Any]] | None = None,
    case_id: int | None = None,
    browser: str = "chromium",
    headless: bool = True,
    viewport_width: int = 1280,
    viewport_height: int = 720,
    environment_id: int | None = None,
    auth_profile_id: int | None = None,
    save_auth_profile_name: str | None = None,
    test_data: dict[str, Any] | None = None,
    timeout_ms: int = 15000,
    max_duration_seconds: int = 120,
    record_trace: bool = True,
    allow_draft_debug: bool = False,
) -> TestRunOut:
    """通过唯一 Playwright 执行内核运行受控 UI 步骤或已审核正式 Web 用例。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    run_title, raw_steps, merged_data, case_version = _resolve_case_context(
        db, project_id, case_id=case_id, name=name, steps=steps, test_data=test_data, allow_draft_debug=allow_draft_debug
    )
    plan = _prepare_execution(
        db, project_id, run_title=run_title, start_url=start_url, raw_steps=raw_steps,
        merged_data=merged_data, environment_id=environment_id, auth_profile_id=auth_profile_id,
    )
    job, run = _create_web_job_and_run(
        db, auth, org_id=org_id, project_id=project_id, plan=plan,
        browser=browser, case_id=case_id, environment_id=environment_id, max_duration_seconds=max_duration_seconds,
    )
    should_capture_auth = bool(save_auth_profile_name) or any(
        st.get("action") == "save_auth_state" for st in plan.rendered_steps
    )
    outcome = run_browser_session(
        run_id=run.id, start_url=plan.start_url, steps=plan.rendered_steps,
        authorized_endpoints=plan.authorized_endpoints, page_objects=plan.page_objects_map,
        browser_name=browser, headless=headless, viewport=(viewport_width, viewport_height),
        storage_state=plan.storage_state, extra_http_headers=plan.env_headers or None,
        timeout_ms=timeout_ms, max_duration_seconds=max_duration_seconds,
        record_trace=record_trace, capture_auth_state=should_capture_auth,
    )
    return _persist_execution_outcome(
        db, auth, org_id, project_id, job=job, run=run, case_id=case_id, case_version=case_version, run_title=plan.run_title,
        browser=browser, rendered_steps=plan.rendered_steps, save_auth_profile_name=save_auth_profile_name, outcome=outcome,
    )


def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
    """向运行中的浏览器执行发送真实取消信号并记录审计。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == "web"))
    if run is None:
        raise AppError(404, "RUN_NOT_FOUND", "Web 执行记录不存在")
    signalled = request_cancel_run(run_id)
    if run.job_id:
        job = db.get(Job, run.job_id)
        if job and job.status in {"queued", "running"}:
            job.status = "cancelled"
    record_audit(
        db,
        action="web_run.cancel",
        resource_type="test_run",
        resource_id=run_id,
        summary=f"请求取消 Web 执行 #{run_id}（signalled={signalled}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return {"run_id": run_id, "cancel_signalled": signalled, "status": "cancelling" if signalled else run.status}
