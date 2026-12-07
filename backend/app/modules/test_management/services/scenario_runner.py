"""可编排业务场景步骤执行器与独立运行服务。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import collect_potential_secrets, redact_sensitive_data, redact_sensitive_text
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.service import render_template
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.test_management.models import BusinessScenario
from app.modules.test_management.schemas.suites_plans import ExecuteRequest
from app.modules.test_management.services.common import (
    build_scenario_snapshot,
    evaluate_condition,
    execute_api_step,
    resolve_env_context,
)


@dataclass
class _StepRuntime:
    project_id: int
    base_url: str
    env_headers: dict[str, str]
    ctx_vars: dict[str, Any]
    timeout_seconds: float
    max_retries: int
    api_snapshots: dict[int, Any] | None = None
    step_fence_fn: Callable[[str, dict[str, Any]], tuple[bool, str]] | None = None
    strict_snapshots: bool = False


def _check_step_prerequisites(
    step: dict[str, Any],
    *,
    stage: str,
    step_id: str,
    step_name: str,
    step_type: str,
    ctx_vars: dict[str, Any],
    step_status_map: dict[str, str],
) -> dict[str, Any] | None:
    """检查步骤依赖与条件分支；不满足时返回 skipped 日志，否则返回 None。"""
    depends_on = step.get("depends_on") or []
    if isinstance(depends_on, str):
        depends_on = [depends_on]
    unmet_deps = [dep for dep in depends_on if step_status_map.get(str(dep)) != "passed"]
    if unmet_deps:
        step_status_map[step_id] = "skipped"
        return {
            "phase": stage,
            "step_id": step_id,
            "step": step_name,
            "type": step_type,
            "status": "skipped",
            "reason": f"依赖步骤未通过：{', '.join(map(str, unmet_deps))}",
        }
    condition = step.get("condition")
    if condition:
        matched, cond_detail = evaluate_condition(condition, ctx_vars)
        if not matched:
            step_status_map[step_id] = "skipped"
            return {
                "phase": stage,
                "step_id": step_id,
                "step": step_name,
                "type": step_type,
                "status": "skipped",
                "condition": cond_detail,
            }
    return None


def _execute_api_step_item(
    db: Session,
    rt: _StepRuntime,
    *,
    stage: str,
    step: dict[str, Any],
    step_id: str,
    step_name: str,
) -> tuple[bool, int, dict[str, Any], str]:
    api_id = step.get("api_definition_id")
    if rt.step_fence_fn is not None:
        ok_fence, fence_err = rt.step_fence_fn(stage, step)
        if not ok_fence:
            log = {
                "phase": stage, "step_id": step_id, "step": step_name,
                "type": "api", "status": "blocked", "fenced_blocked": True, "error": fence_err,
            }
            return False, 0, log, fence_err
    api: Any = rt.api_snapshots.get(int(api_id)) if (rt.api_snapshots and api_id is not None) else None
    if api is None and not rt.strict_snapshots:
        api = db.scalar(
            select(ApiDefinition).where(
                ApiDefinition.id == api_id,
                ApiDefinition.project_id == rt.project_id,
                ApiDefinition.deleted_at.is_(None),
            )
        )
    if api is None:
        err = f"接口 #{api_id} 缺少已授权快照或已不存在，未发起外部请求"
        log = {"phase": stage, "step_id": step_id, "step": step_name, "type": "api", "status": "failed", "error": err}
        return False, 0, log, err
    ok, elapsed, log, err = execute_api_step(
        db,
        project_id=rt.project_id,
        api=api,
        base_url=rt.base_url,
        env_headers=rt.env_headers,
        context_vars=rt.ctx_vars,
        assertions=step.get("assertions") or [],
        extract_rules=step.get("extract") or [],
        body_override=step.get("body_override"),
        headers_override=step.get("headers_override"),
        params_override=step.get("params_override"),
        timeout_seconds=rt.timeout_seconds,
        is_idempotent=bool(step.get("is_idempotent", True)),
        max_retries=rt.max_retries,
    )
    log.update({"phase": stage, "step_id": step_id, "step": step_name, "type": "api", "status": "passed" if ok else "failed"})
    return ok, elapsed, log, err


def _execute_single_step(
    db: Session,
    rt: _StepRuntime,
    *,
    stage: str,
    step: dict[str, Any],
    step_id: str,
    step_name: str,
    step_type: str,
) -> tuple[bool, int, dict[str, Any], str]:
    if step_type == "api":
        return _execute_api_step_item(db, rt, stage=stage, step=step, step_id=step_id, step_name=step_name)
    if step_type == "assert":
        ok, detail = evaluate_condition(step.get("assertion") or step.get("rule"), rt.ctx_vars)
        log = {
            "phase": stage,
            "step_id": step_id,
            "step": step_name,
            "type": "assert",
            "status": "passed" if ok else "failed",
            "detail": detail,
        }
        return ok, 0, log, "" if ok else f"业务断言失败：{detail}"
    if isinstance(step.get("set_vars"), dict):
        rt.ctx_vars.update(render_template(step["set_vars"], rt.ctx_vars))
    return True, 0, {"phase": stage, "step_id": step_id, "step": step_name, "type": step_type, "status": "passed"}, ""


def _run_global_assertions(
    assertions: list[dict[str, Any]],
    ctx_vars: dict[str, Any],
    *,
    stop_on_failure: bool,
) -> tuple[bool, list[dict[str, Any]], str]:
    all_ok, first_err = True, ""
    logs: list[dict[str, Any]] = []
    for idx, rule in enumerate(assertions, start=1):
        ok, detail = evaluate_condition(rule, ctx_vars)
        logs.append({
            "phase": "assertion",
            "step_id": f"assert_{idx}",
            "step": str(rule.get("name") or f"全局业务断言 {idx}"),
            "type": "assert",
            "status": "passed" if ok else "failed",
            "detail": detail,
        })
        if not ok:
            all_ok = False
            first_err = first_err or f"全局业务断言失败：{detail}"
            if stop_on_failure:
                break
    return all_ok, logs, first_err


def _resolve_scenario_job(
    db: Session,
    *,
    org_id: int,
    project_id: int,
    user_id: int,
    sc: BusinessScenario,
    body: ExecuteRequest,
) -> tuple[Job, TestRun | None]:
    job = ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="scenario",
        user_id=user_id,
        payload={"scenario_id": sc.id, "scenario_version": sc.version},
        idempotency_key=body.idempotency_key,
        max_retries=body.max_retries,
    )
    if body.idempotency_key:
        existing_run = db.scalar(select(TestRun).where(TestRun.job_id == job.id))
        if existing_run is not None:
            return job, existing_run
    return job, None


class ScenarioRunner:
    """业务场景步骤执行与独立运行编排器。"""

    @staticmethod
    def run_step_list(
        db: Session,
        *,
        project_id: int,
        phase: str,
        steps: list[dict[str, Any]],
        base_url: str,
        env_headers: dict[str, str],
        ctx_vars: dict[str, Any],
        step_status_map: dict[str, str],
        stop_on_failure: bool,
        timeout_seconds: float,
        max_retries: int,
        api_snapshots: dict[int, Any] | None = None,
        step_fence_fn: Callable[[str, dict[str, Any]], tuple[bool, str]] | None = None,
        strict_snapshots: bool = False,
    ) -> tuple[bool, int, list[dict[str, Any]], str]:
        """按阶段执行步骤列表（支持步骤依赖、条件分支、变量设置/提取、接口调用与业务断言）。"""
        rt = _StepRuntime(
            project_id, base_url, env_headers, ctx_vars, timeout_seconds, max_retries,
            api_snapshots, step_fence_fn, strict_snapshots,
        )
        logs: list[dict[str, Any]] = []
        stage_ms, stage_ok, first_err = 0, True, ""

        for idx, step in enumerate(steps or [], start=1):
            step_id = str(step.get("step_id") or f"{phase}_{idx}")
            step_name = str(step.get("name") or f"{phase} 步骤 {idx}")
            step_type = str(step.get("type") or "api").lower()

            skip_log = _check_step_prerequisites(
                step, stage=phase, step_id=step_id, step_name=step_name,
                step_type=step_type, ctx_vars=ctx_vars, step_status_map=step_status_map,
            )
            if skip_log is not None:
                logs.append(skip_log)
                continue

            ok, elapsed, log, err = _execute_single_step(
                db, rt, stage=phase, step=step, step_id=step_id, step_name=step_name, step_type=step_type
            )
            stage_ms += elapsed
            step_status_map[step_id] = "passed" if ok else "failed"
            logs.append(log)
            if not ok:
                stage_ok = False
                first_err = first_err or err
                if stop_on_failure:
                    break
        return stage_ok, stage_ms, logs, first_err

    @staticmethod
    def run_scenario_into_run(
        db: Session, *, project_id: int, sc: BusinessScenario, run: TestRun, base_url: str,
        env_headers: dict[str, str], initial_vars: dict[str, Any], timeout_seconds: float = 15.0,
        max_retries: int = 0, case_id: int | None = None, case_title: str | None = None,
        metrics_extra: dict[str, Any] | None = None, api_snapshots: dict[int, Any] | None = None,
        step_fence_fn: Callable[[str, dict[str, Any]], tuple[bool, str]] | None = None,
        strict_snapshots: bool = False,
    ) -> tuple[bool, int, str]:
        """在指定 TestRun 中执行业务场景（供独立场景执行与用例直接运行复用，结果全链路脱敏）。"""
        ctx_vars = {**(sc.input_params or {}), **initial_vars}
        step_status_map: dict[str, str] = {}
        all_logs: list[dict[str, Any]] = []
        total_ms, all_ok, first_err = 0, True, ""
        base_kw: dict[str, Any] = {
            "project_id": project_id, "base_url": base_url, "env_headers": env_headers,
            "ctx_vars": ctx_vars, "step_status_map": step_status_map, "timeout_seconds": timeout_seconds,
            "api_snapshots": api_snapshots, "step_fence_fn": step_fence_fn, "strict_snapshots": strict_snapshots,
        }
        if sc.setup_steps:
            ok, ms, logs, err = ScenarioRunner.run_step_list(
                db, phase="setup", steps=sc.setup_steps, stop_on_failure=True, max_retries=max_retries, **base_kw
            )
            total_ms += ms
            all_logs.extend(logs)
            if not ok:
                all_ok, first_err = False, err
        if all_ok:
            ok, ms, logs, err = ScenarioRunner.run_step_list(
                db, phase="main", steps=sc.steps or [], stop_on_failure=sc.stop_on_failure, max_retries=max_retries, **base_kw
            )
            total_ms += ms
            all_logs.extend(logs)
            if not ok:
                all_ok, first_err = False, first_err or err
        if all_ok and sc.assertions:
            a_ok, a_logs, a_err = _run_global_assertions(sc.assertions, ctx_vars, stop_on_failure=sc.stop_on_failure)
            all_logs.extend(a_logs)
            if not a_ok:
                all_ok, first_err = False, first_err or a_err
        if sc.teardown_steps:
            t_ok, t_ms, t_logs, t_err = ScenarioRunner.run_step_list(
                db, phase="teardown", steps=sc.teardown_steps, stop_on_failure=False, max_retries=0, **base_kw
            )
            total_ms += t_ms
            all_logs.extend(t_logs)
            if not t_ok and not first_err:
                first_err = f"数据清理警告：{t_err}"

        known_secrets = collect_potential_secrets(
            [env_headers, ctx_vars, sc.setup_steps, sc.steps, sc.teardown_steps, sc.assertions], strict_header_mode=True
        )
        safe_logs = redact_sensitive_data(all_logs, known_secrets=known_secrets, strict_header_mode=True)
        safe_err = redact_sensitive_text(first_err, known_secrets=known_secrets)
        safe_output_vars = redact_sensitive_data(ctx_vars, known_secrets=known_secrets, strict_header_mode=True)
        ExecutionService.add_result(
            db, run=run, case_id=case_id, case_title=case_title or sc.name, status="passed" if all_ok else "failed",
            duration_ms=total_ms, actual_result=f"共记录 {len(safe_logs)} 步（含准备/主流程/断言/清理）",
            error_message=safe_err, step_logs=safe_logs,
            metrics_json={
                "scenario_id": sc.id, "scenario_version": sc.version,
                "output_vars": {k: str(v) for k, v in (safe_output_vars or {}).items()}, **(metrics_extra or {}),
            },
        )
        return all_ok, total_ms, safe_err

    @staticmethod
    def execute_scenario(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        """独立执行可编排业务场景，接入统一 ExecutionService 并记录脱敏版本快照。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == scenario_id, BusinessScenario.project_id == project_id, BusinessScenario.deleted_at.is_(None)
            )
        )
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")
        job, existing_run = _resolve_scenario_job(db, org_id=org_id, project_id=project_id, user_id=auth.user_id, sc=sc, body=body)
        if existing_run is not None:
            return TestRunOut.model_validate(existing_run)
        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type="scenario",
            name=f"场景执行：{sc.name} (v{sc.version})", user_id=auth.user_id, job_id=job.id, environment_id=body.environment_id,
        )
        base_url, env_headers, ctx_vars = resolve_env_context(db, project_id, body.environment_id, body.variables)
        all_ok, _, first_err = ScenarioRunner.run_scenario_into_run(
            db, project_id=project_id, sc=sc, run=run, base_url=base_url, env_headers=env_headers,
            initial_vars=ctx_vars, timeout_seconds=body.timeout_seconds, max_retries=body.max_retries,
        )
        ExecutionService.finalize_run(
            db, run, summary_extra={
                "scenario_id": sc.id, "scenario_version": sc.version,
                "scenario_snapshot": redact_sensitive_data(build_scenario_snapshot(sc), strict_header_mode=True),
            },
        )
        ExecutionService.finish_job(db, job, status="succeeded" if all_ok else "failed", error_message=first_err)
        if body.generate_report:
            db.add(Report(
                project_id=project_id, run_id=run.id, report_type="api", title=run.name,
                summary_json=redact_sensitive_data(run.summary_json, strict_header_mode=True), created_by=auth.user_id,
            ))
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
