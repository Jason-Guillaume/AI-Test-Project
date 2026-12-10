"""流水线单步骤执行、状态持久化与报告文件采集。"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.automation.dag import render_template
from app.modules.automation.models import PipelineStepRun
from app.modules.automation.reporters import (
    ParsedTestCaseResult,
    parse_allure_results_dir,
    parse_junit_xml_file,
)
from app.modules.automation.runner import (
    StepExecutionResult,
    build_sanitized_env,
    build_step_log_storage_path,
    run_local_command,
)
from app.modules.automation.schemas import PipelineStepSpec
from app.modules.automation.workspace import validate_subpath_within_workspace
from app.modules.execution.engine import ExecutionContext
from app.modules.execution.service import ExecutionService


@dataclass(slots=True)
class StepRuntimeEnv:
    """单次流水线运行传递给步骤执行器的只读环境快照。"""

    project_id: int
    pipeline_run_id: int
    test_run_id: int
    run_dir: Path
    params: dict[str, Any]
    base_env: dict[str, str]
    secret_env: dict[str, str]
    runtime_cfg: dict[str, Any]
    network_policy: str
    max_cpu_seconds: int | None
    max_memory_mb: int | None


def mark_steps_skipped(pipeline_run_id: int, step_keys: list[str], reason: str) -> None:
    """批量将尚未执行的步骤标记为 skipped。"""
    with SessionLocal() as db:
        rows = db.scalars(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == pipeline_run_id,
                PipelineStepRun.step_key.in_(step_keys),
            )
        ).all()
        now = datetime.now(UTC)
        for row in rows:
            if row.status == "queued":
                row.status = "skipped"
                row.error_message = reason
                row.finished_at = now
        db.commit()


def _mark_step_running(
    project_id: int, pipeline_run_id: int, step_key: str, rendered_cmd: str | list[str]
) -> None:
    with SessionLocal() as db:
        srow = db.scalar(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == pipeline_run_id,
                PipelineStepRun.step_key == step_key,
            )
        )
        if srow:
            srow.status = "running"
            srow.command = " ".join(rendered_cmd) if isinstance(rendered_cmd, list) else rendered_cmd
            srow.log_storage_path = build_step_log_storage_path(project_id, pipeline_run_id, step_key)
            srow.started_at = datetime.now(UTC)
            db.commit()


def _persist_step_result(
    rt: StepRuntimeEnv,
    step_key: str,
    res: StepExecutionResult,
) -> None:
    with SessionLocal() as db:
        log_art = ExecutionService.register_existing_artifact(
            db,
            project_id=rt.project_id,
            run_id=rt.test_run_id,
            kind="log",
            name=f"step_{step_key}.log",
            storage_path=res.log_storage_path,
            size_bytes=res.log_size_bytes,
            sha256=res.log_sha256,
            content_type="text/plain; charset=utf-8",
        )
        srow = db.scalar(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == rt.pipeline_run_id,
                PipelineStepRun.step_key == step_key,
            )
        )
        if srow:
            srow.status = res.status
            srow.exit_code = res.exit_code
            srow.pid = res.pid
            srow.duration_ms = res.duration_ms
            srow.log_storage_path = res.log_storage_path
            srow.log_artifact_id = log_art.id
            srow.output_vars = res.output_vars
            srow.error_message = res.error_message
            srow.finished_at = res.finished_at
        db.commit()


def _render_step_command_and_env(
    spec: PipelineStepSpec,
    rt: StepRuntimeEnv,
    step_outputs: dict[str, dict[str, Any]],
) -> tuple[str | list[str], dict[str, str], list[str]]:
    render_ctx = {
        "params": rt.params,
        "env": rt.base_env,
        "steps": {k: {"outputs": v} for k, v in step_outputs.items()},
    }
    if isinstance(spec.command, list):
        rendered_cmd: str | list[str] = [render_template(part, render_ctx) for part in spec.command]
    else:
        rendered_cmd = render_template(spec.command, render_ctx)

    step_env_extra = {k: render_template(v, render_ctx) for k, v in (spec.env or {}).items()}
    step_env_extra["ATP_PIPELINE_RUN_ID"] = str(rt.pipeline_run_id)
    step_env_extra["ATP_STEP_ID"] = spec.id
    env, secret_values = build_sanitized_env(
        base_env=rt.base_env,
        extra_env=step_env_extra,
        secret_env=rt.secret_env,
        network_policy=rt.network_policy,
    )
    return rendered_cmd, env, secret_values


def execute_single_step(
    *,
    spec: PipelineStepSpec,
    rt: StepRuntimeEnv,
    step_outputs: dict[str, dict[str, Any]],
    ctx: ExecutionContext,
    hooks_lock: threading.Lock,
    active_cancel_hooks: list[Callable[[], None]],
) -> tuple[str, StepExecutionResult, Path]:
    """执行单个流水线步骤（支持步骤级重试、取消钩子注册与日志产物入库）。"""
    rendered_cmd, env, secret_values = _render_step_command_and_env(spec, rt, step_outputs)
    step_timeout = spec.timeout_seconds or ctx.timeout_seconds
    max_attempts = 1 + max(0, spec.retries)
    last_res: StepExecutionResult | None = None

    _mark_step_running(rt.project_id, rt.pipeline_run_id, spec.id, rendered_cmd)
    ctx.emit_event("step.started", f"开始执行步骤 {spec.name} ({spec.id})", data={"step_key": spec.id})

    def _on_pid(pid_val: int) -> None:
        ctx.heartbeat(pid=pid_val)
        with SessionLocal() as db:
            srow = db.scalar(
                select(PipelineStepRun).where(
                    PipelineStepRun.pipeline_run_id == rt.pipeline_run_id,
                    PipelineStepRun.step_key == spec.id,
                )
            )
            if srow:
                srow.pid = pid_val
                db.commit()

    def _register_step_hook(hook: Callable[[], None]) -> None:
        with hooks_lock:
            active_cancel_hooks.append(hook)

    for attempt in range(max_attempts):
        last_res = run_local_command(
            command=rendered_cmd,
            workspace_root=rt.run_dir,
            working_subpath=spec.working_dir,
            env=env,
            secret_values=secret_values,
            project_id=rt.project_id,
            run_id=rt.pipeline_run_id,
            step_key=spec.id,
            timeout_seconds=step_timeout,
            max_cpu_seconds=rt.max_cpu_seconds,
            max_memory_mb=rt.max_memory_mb,
            runtime_config=rt.runtime_cfg,
            network_policy=rt.network_policy,
            is_cancelled=ctx.is_cancel_requested,
            on_pid=_on_pid,
            on_heartbeat=lambda: ctx.heartbeat(),
            register_cancel_hook=_register_step_hook,
        )
        if last_res.status in {"succeeded", "cancelled"} or attempt == max_attempts - 1:
            break
        ctx.emit_event("step.retrying", f"步骤 {spec.id} 重试（第 {attempt + 1} 次）", data={"step_key": spec.id})

    assert last_res is not None
    _persist_step_result(rt, spec.id, last_res)
    step_cwd = validate_subpath_within_workspace(rt.run_dir, spec.working_dir)
    return spec.id, last_res, step_cwd


def collect_step_reports(
    spec: PipelineStepSpec,
    step_cwd: Path,
    parsed_cases: list[ParsedTestCaseResult],
    allure_results_dirs: list[Path],
    artifact_globs: list[str],
    diagnostics: list[dict[str, Any]] | None = None,
) -> None:
    """双流采集单步骤生成的真实 JUnit XML 与 Allure Results（带 step_key 溯源，后续统一对账不丢失标签也不双计）。"""
    for jxml in spec.junit_xml_paths:
        jpath = validate_subpath_within_workspace(step_cwd, jxml)
        parsed_cases.extend(parse_junit_xml_file(jpath, step_key=spec.id, diagnostics=diagnostics))
    if spec.allure_results_dir:
        adir = validate_subpath_within_workspace(step_cwd, spec.allure_results_dir)
        if adir.exists() and adir.is_dir():
            allure_results_dirs.append(adir)
            parsed_cases.extend(parse_allure_results_dir(adir, step_key=spec.id, diagnostics=diagnostics))
    artifact_globs.extend(spec.artifact_globs)
