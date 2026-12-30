"""流水线单步骤执行、状态持久化与报告文件采集。"""
from __future__ import annotations

import hashlib
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.dag import render_template
from app.modules.automation.models import PipelineRun, PipelineStepRun
from app.modules.automation.reporters import (
    ParsedTestCaseResult,
    parse_allure_results_dir,
    parse_junit_xml_file,
)
from app.modules.automation.runner import (
    StepExecutionResult,
    build_sanitized_env,
    build_step_log_storage_path,
    mask_sensitive_text,
    run_local_command,
)
from app.modules.automation.schemas import PipelineStepSpec
from app.modules.automation.workspace import validate_subpath_within_workspace
from app.modules.execution.engine import ExecutionContext
from app.modules.execution.models import Job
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


def _lock_step(
    db: Session, project_id: int, run_id: int, key: str, ctx: ExecutionContext | None,
) -> PipelineStepRun:
    if ctx:
        job = db.get(Job, ctx.job_id, with_for_update=True)
        if not job or job.status != "running" or job.claim_token != ctx.claim_token or job.attempt_no != ctx.attempt_no:
            raise RuntimeError("步骤执行权已失效")
    stmt = select(PipelineRun).where(PipelineRun.id == run_id, PipelineRun.project_id == project_id)
    if ctx:
        stmt = stmt.where(PipelineRun.job_id == ctx.job_id)
    run = db.scalar(stmt.with_for_update())
    if not run or run.status != "running":
        raise RuntimeError("流水线已停止")
    return db.scalars(select(PipelineStepRun).where(
        PipelineStepRun.pipeline_run_id == run_id, PipelineStepRun.step_key == key,
    ).with_for_update()).one()


def _mark_step_running(
    project_id: int, pipeline_run_id: int, step_key: str, rendered_cmd: str | list[str],
    *, ctx: ExecutionContext | None = None, nonce: str = "", secrets: list[str] | None = None,
    retry_reason: str = "",
) -> int:
    with SessionLocal() as db:
        row = _lock_step(db, project_id, pipeline_run_id, step_key, ctx)
        attempt = len(row.attempts) + 1
        if row.status not in {"queued", "running"} or (row.attempts and row.attempts[-1]["status"] == "running"):
            raise RuntimeError("步骤已结束或正在执行")
        row.status = "running"
        command = " ".join(rendered_cmd) if isinstance(rendered_cmd, list) else rendered_cmd
        row.command = mask_sensitive_text(command, secrets)
        row.log_storage_path = build_step_log_storage_path(project_id, pipeline_run_id, step_key, attempt, nonce)
        row.log_artifact_id = row.pid = None
        started = datetime.now(UTC)
        row.started_at = row.started_at or started
        entry: dict[str, Any] = {
            "attempt": attempt, "status": "running", "started_at": started.isoformat(),
            "log_storage_path": row.log_storage_path,
        }
        if retry_reason:
            entry["retry_reason"] = retry_reason[:500]
        row.attempts = [*row.attempts, entry]
        db.commit()
        return attempt


def _persist_step_result(
    rt: StepRuntimeEnv, step_key: str, res: StepExecutionResult, ctx: ExecutionContext, retry: bool,
) -> None:
    with SessionLocal() as db:
        row = _lock_step(db, rt.project_id, rt.pipeline_run_id, step_key, ctx)
        if row.status != "running" or row.log_storage_path != res.log_storage_path or row.attempts[-1]["status"] != "running":
            raise RuntimeError("步骤尝试已过期")
        log_art = ExecutionService.register_existing_artifact(
            db, project_id=rt.project_id, run_id=rt.test_run_id, kind="log",
            name=f"step_{step_key}_attempt_{len(row.attempts)}.log",
            storage_path=res.log_storage_path, size_bytes=res.log_size_bytes,
            sha256=res.log_sha256, content_type="text/plain; charset=utf-8",
        )
        row.attempts = [*row.attempts[:-1], {
            **row.attempts[-1], "status": res.status, "finished_at": res.finished_at.isoformat(),
            "duration_ms": res.duration_ms, "exit_code": res.exit_code, "error_message": res.error_message,
            "log_artifact_id": log_art.id, "size_bytes": res.log_size_bytes, "sha256": res.log_sha256,
            "truncated": res.truncated,
        }]
        row.log_artifact_id = log_art.id
        row.duration_ms += res.duration_ms
        if not retry:
            row.status = res.status
            row.exit_code = res.exit_code
            row.pid = res.pid
            row.output_vars = res.output_vars
            row.error_message = res.error_message
            row.finished_at = res.finished_at
        db.commit()


def _stat_existing_log(storage_path: str) -> tuple[int, str] | None:
    try:
        abs_path = resolve_artifact_path(storage_path)
    except ValueError:
        return None
    if not abs_path.exists() or not abs_path.is_file():
        return None
    hasher = hashlib.sha256()
    size_bytes = 0
    with abs_path.open("rb") as fp:
        while chunk := fp.read(65536):
            hasher.update(chunk)
            size_bytes += len(chunk)
    return size_bytes, hasher.hexdigest()


def _record_interruption(rt: StepRuntimeEnv, key: str, ctx: ExecutionContext, number: int, nonce: str, reason: str) -> None:
    """只收口当前拥有的未完成尝试，不将可能包含执行参数的原始异常写入数据库。"""
    with SessionLocal() as db:
        try:
            row = _lock_step(db, rt.project_id, rt.pipeline_run_id, key, ctx)
        except RuntimeError:
            return
        path = build_step_log_storage_path(rt.project_id, rt.pipeline_run_id, key, number, nonce)
        if row.status != "running" or row.log_storage_path != path or not row.attempts or row.attempts[-1]["status"] != "running":
            return
        finished = datetime.now(UTC)
        started_raw = row.attempts[-1].get("started_at")
        duration_ms = 0
        if isinstance(started_raw, str):
            try:
                started_dt = datetime.fromisoformat(started_raw)
                duration_ms = max(1, int((finished - started_dt).total_seconds() * 1000))
            except ValueError:
                duration_ms = 0
        extra: dict[str, Any] = {"duration_ms": duration_ms}
        log_stat = _stat_existing_log(path)
        if log_stat is not None:
            size_bytes, digest = log_stat
            log_art = ExecutionService.register_existing_artifact(
                db, project_id=rt.project_id, run_id=rt.test_run_id, kind="log",
                name=f"step_{key}_attempt_{number}.log", storage_path=path,
                size_bytes=size_bytes, sha256=digest, content_type="text/plain; charset=utf-8",
            )
            row.log_artifact_id = log_art.id
            extra.update({"log_artifact_id": log_art.id, "size_bytes": size_bytes, "sha256": digest})
        row.status = "failed"
        row.finished_at = finished
        row.duration_ms += duration_ms
        row.error_message = reason
        row.attempts = [*row.attempts[:-1], {
            **row.attempts[-1], "status": "interrupted", "error_message": row.error_message,
            "finished_at": finished.isoformat(), **extra,
        }]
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

    ctx.emit_event("step.started", f"开始执行步骤 {spec.name} ({spec.id})", data={"step_key": spec.id})

    def _on_pid(pid_val: int) -> None:
        ctx.heartbeat(pid=pid_val)
        with SessionLocal() as db:
            try:
                row = _lock_step(db, rt.project_id, rt.pipeline_run_id, spec.id, ctx)
            except RuntimeError:
                return
            if row.status == "running" and row.log_storage_path == build_step_log_storage_path(
                rt.project_id, rt.pipeline_run_id, spec.id, number, nonce,
            ):
                row.pid = pid_val
                db.commit()

    def _register_step_hook(hook: Callable[[], None]) -> None:
        with hooks_lock:
            active_cancel_hooks.append(hook)

    retry_reason = ""
    for attempt in range(max_attempts):
        nonce = uuid.uuid4().hex
        number = _mark_step_running(
            rt.project_id, rt.pipeline_run_id, spec.id, rendered_cmd,
            ctx=ctx, nonce=nonce, secrets=secret_values, retry_reason=retry_reason,
        )
        try:
            last_res = run_local_command(
                attempt=number, nonce=nonce,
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
        except Exception as exc:
            reason = "步骤执行中断，请检查执行环境与工作目录"
            if isinstance(exc, FileNotFoundError):
                reason = "步骤执行中断，找不到可执行文件或工作目录，请核对命令与路径"
            elif isinstance(exc, PermissionError):
                reason = "步骤执行中断，请检查程序执行权限与工作目录权限"
            _record_interruption(rt, spec.id, ctx, number, nonce, reason)
            raise RuntimeError(reason) from None
        retry = last_res.status in {"failed", "timed_out"} and attempt + 1 < max_attempts and not ctx.is_cancel_requested()
        _persist_step_result(rt, spec.id, last_res, ctx, retry)
        if not retry:
            break
        retry_reason = last_res.error_message or f"上次执行状态={last_res.status}"
        ctx.emit_event("step.retrying", f"步骤 {spec.id} 重试（第 {attempt + 1} 次）", data={"step_key": spec.id})

    assert last_res is not None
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
