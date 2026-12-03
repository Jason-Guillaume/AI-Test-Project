"""受控脚本白名单运行与统一执行协议（Job/TestRun/TestResult/Artifact/Report）持久化模块。"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import LocalProject
from app.modules.automation.runner_utils import (
    build_sanitized_env,
    make_preexec_limits,
    mask_sensitive_text,
    terminate_process_tree,
)
from app.modules.automation.script_isolation import execute_in_oci_container, isolation_capability, script_workspace
from app.modules.automation.script_schemas import ScriptRunOut
from app.modules.automation.workspace import validate_authorized_path, validate_subpath_within_workspace
from app.modules.execution.models import Job, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import Environment
from app.modules.reports.models import Report
from app.modules.system.service import record_audit

MAX_OUTPUT_CHARS = 65536
ALLOWED_SCRIPT_SUFFIXES = {".py"}


def _decrypt_project_secrets(lp: LocalProject) -> dict[str, str]:
    """安全解密本地项目敏感环境变量。"""
    if not lp.secret_env_encrypted:
        return {}
    try:
        raw = json.loads(decrypt_secret(lp.secret_env_encrypted))
        return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _load_env_vars(db: Session, project_id: int, environment_id: int | None) -> dict[str, str]:
    """加载可选项目环境的非敏感运行变量。"""
    if environment_id is None:
        return {}
    env_row = db.scalar(
        select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id)
    )
    if env_row is None:
        raise AppError(404, "ENV_NOT_FOUND", "指定测试环境不存在或不属于当前项目")
    extra: dict[str, str] = {}
    if env_row.base_url:
        extra["TEST_BASE_URL"] = env_row.base_url
    for k, v in (env_row.variables or {}).items():
        if k and v is not None:
            extra[str(k)] = str(v)
    return extra


def _truncate_and_mask(text: str, secret_values: list[str]) -> str:
    """对子进程输出进行敏感词脱敏与长度截断。"""
    masked = mask_sensitive_text(text or "", secret_values)
    if len(masked) > MAX_OUTPUT_CHARS:
        return masked[:MAX_OUTPUT_CHARS] + "\n...[输出已截断]"
    return masked


def _execute_whitelist_process(
    *,
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
) -> tuple[int, str, str, bool, int]:
    """以 shell=False 和独立进程组受控执行白名单脚本，超时强杀进程树。"""
    started = time.perf_counter()
    timed_out = False
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        shell=False,
        preexec_fn=make_preexec_limits(timeout_seconds + 5, 1024),
    )
    try:
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout_seconds)
        exit_code = int(proc.returncode if proc.returncode is not None else -1)
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate_process_tree(proc.pid)
        try:
            stdout_raw, stderr_raw = proc.communicate(timeout=3)
        except Exception:  # noqa: BLE001
            stdout_raw, stderr_raw = "", ""
        exit_code = -9
    duration_ms = max(1, int((time.perf_counter() - started) * 1000))
    return exit_code, stdout_raw or "", stderr_raw or "", timed_out, duration_ms


def _classify_run_outcome(exit_code: int, timed_out: bool, timeout_seconds: int) -> tuple[str, str, str, str, str]:
    """根据退出码与超时状态映射统一状态（绝不将无用例/超时/失败伪造为通过）。"""
    if timed_out:
        msg = f"脚本执行超时（>{timeout_seconds}s），已强制终止进程组"
        return "timed_out", "failed", "timed_out", "failed", msg
    if exit_code == 0:
        return "passed", "passed", "succeeded", "passed", ""
    if exit_code == 5:
        msg = "pytest 未收集到可执行测试用例（exit_code=5）"
        return "incomplete", "unexecuted", "failed", "incomplete", msg
    return "failed", "failed", "failed", "failed", f"脚本退出码非零（exit_code={exit_code}）"


def _save_run_log_and_result(
    db: Session,
    *,
    project_id: int,
    local_project_id: int,
    norm_rel: str,
    run: TestRun,
    result_status: str,
    exit_code: int,
    timed_out: bool,
    duration_ms: int,
    err_msg: str,
    stdout_text: str,
    stderr_text: str,
) -> int:
    """落库单次脚本运行的日志 Artifact 与 TestResult，返回日志产物 ID。"""
    combined_log = (
        f"=== CMD ===\npytest {norm_rel} -q --tb=short\n\n"
        f"=== STDOUT ===\n{stdout_text}\n\n=== STDERR ===\n{stderr_text}\n"
    )
    log_art = ExecutionService.save_artifact(
        db,
        project_id=project_id,
        run_id=run.id,
        kind="log",
        filename=f"script_run_{run.id}.log",
        content=combined_log.encode("utf-8"),
        content_type="text/plain; charset=utf-8",
    )
    ExecutionService.add_result(
        db,
        run=run,
        case_title=f"脚本：{norm_rel}",
        status=result_status,
        duration_ms=duration_ms,
        actual_result=f"exit_code={exit_code}",
        error_message=err_msg,
        metrics_json={
            "local_project_id": local_project_id,
            "rel_path": norm_rel,
            "exit_code": exit_code,
            "timed_out": timed_out,
        },
    )
    return log_art.id


def _persist_script_run_records(
    db: Session,
    *,
    auth: AuthContext,
    org_id: int,
    project_id: int,
    local_project_id: int,
    norm_rel: str,
    job: Job,
    run: TestRun,
    exit_code: int,
    timed_out: bool,
    timeout_seconds: int,
    duration_ms: int,
    stdout_text: str,
    stderr_text: str,
) -> ScriptRunOut:
    """持久化脚本运行日志产物、测试结果、统一执行记录、报告与审计日志。"""
    status_str, result_status, job_status, run_override, err_msg = _classify_run_outcome(
        exit_code, timed_out, timeout_seconds
    )
    log_art_id = _save_run_log_and_result(
        db,
        project_id=project_id,
        local_project_id=local_project_id,
        norm_rel=norm_rel,
        run=run,
        result_status=result_status,
        exit_code=exit_code,
        timed_out=timed_out,
        duration_ms=duration_ms,
        err_msg=err_msg,
        stdout_text=stdout_text,
        stderr_text=stderr_text,
    )
    ExecutionService.finalize_run(
        db,
        run,
        override_status=run_override,
        override_duration_ms=duration_ms,
        summary_extra={"local_project_id": local_project_id, "rel_path": norm_rel, "exit_code": exit_code, "log_artifact_id": log_art_id},
    )
    ExecutionService.finish_job(db, job, status=job_status, error_message=err_msg)
    report = Report(
        project_id=project_id, run_id=run.id, report_type="local_pipeline",
        title=f"脚本运行报告：{norm_rel}", summary_json=run.summary_json, created_by=auth.user_id,
    )
    db.add(report)
    db.flush()
    record_audit(
        db,
        action="script_file.run",
        resource_type="script_file",
        resource_id=run.id,
        summary=f"受控运行脚本：{norm_rel}（status={status_str}，exit_code={exit_code}）",
        detail={"local_project_id": local_project_id, "rel_path": norm_rel, "run_id": run.id, "exit_code": exit_code},
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return ScriptRunOut(
        run_id=run.id, job_id=job.id, report_id=report.id, status=status_str,
        exit_code=exit_code, duration_ms=duration_ms, stdout=stdout_text, stderr=stderr_text, log_artifact_id=log_art_id,
    )


def run_script_file(
    db: Session, auth: AuthContext, project_id: int, local_project_id: int, *,
    rel_path: str, environment_id: int | None = None, timeout_seconds: int = 60,
) -> ScriptRunOut:
    """受控白名单运行单个测试脚本，并将真实运行结果、日志产物与报告持久化落库。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    lp = db.scalar(select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id))
    if lp is None:
        raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")
    gate = isolation_capability()
    if not gate["enabled"]:
        raise AppError(503, "SCRIPT_SANDBOX_UNAVAILABLE", str(gate["reason"]))

    root = validate_authorized_path(lp.root_path, must_exist=True)
    target = validate_subpath_within_workspace(root, rel_path)
    if not target.exists() or not target.is_file():
        raise AppError(404, "SCRIPT_FILE_NOT_FOUND", f"脚本文件不存在：{rel_path}")
    if target.suffix.lower() not in ALLOWED_SCRIPT_SUFFIXES:
        raise AppError(400, "UNSUPPORTED_SCRIPT_TYPE", "当前仅支持受控运行 .py 测试脚本")

    norm_rel = target.relative_to(root).as_posix()
    safe_timeout = min(max(int(timeout_seconds), 1), 300)
    extra_env = _load_env_vars(db, project_id, environment_id)
    base_env = {str(k): str(v) for k, v in (lp.env_vars or {}).items()}
    safe_env, secret_values = build_sanitized_env(base_env, extra_env, _decrypt_project_secrets(lp))

    job = ExecutionService.create_job(
        db, org_id=org_id, project_id=project_id, job_type="local_pipeline", user_id=auth.user_id,
        payload={"local_project_id": lp.id, "rel_path": norm_rel, "environment_id": environment_id},
        timeout_seconds=safe_timeout,
    )
    run = ExecutionService.create_run(
        db, org_id=org_id, project_id=project_id, run_type="local_pipeline", name=f"脚本运行：{norm_rel}",
        user_id=auth.user_id, job_id=job.id, environment_id=environment_id,
    )
    with script_workspace(gate, root, target, norm_rel) as (run_root, run_target):
        if gate.get("backend") == "oci":
            exit_code, stdout_raw, stderr_raw, timed_out, duration_ms = execute_in_oci_container(
                capability=gate, workspace=run_root, rel_path=norm_rel, env_vars=safe_env,
                timeout_seconds=safe_timeout, job_id=job.id,
            )
        else:
            exit_code, stdout_raw, stderr_raw, timed_out, duration_ms = _execute_whitelist_process(
                cmd=[sys.executable, "-m", "pytest", str(run_target), "-q", "--tb=short"],
                cwd=run_root, env=safe_env, timeout_seconds=safe_timeout,
            )
    return _persist_script_run_records(
        db, auth=auth, org_id=org_id, project_id=project_id, local_project_id=lp.id, norm_rel=norm_rel,
        job=job, run=run, exit_code=exit_code, timed_out=timed_out, timeout_seconds=safe_timeout,
        duration_ms=duration_ms, stdout_text=_truncate_and_mask(stdout_raw, secret_values),
        stderr_text=_truncate_and_mask(stderr_raw, secret_values),
    )
