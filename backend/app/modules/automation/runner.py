"""受限本地 Runner（受限容器 / 受限子进程执行、进程树终止、实时日志增量脱敏与资源回收）。

严禁在 FastAPI 请求线程中阻塞执行，严禁使用字符串拼接伪造执行结果或日志。
"""
from __future__ import annotations

import codecs
import hashlib
import os
import selectors
import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from app.core.storage import get_storage_root
from app.modules.automation.isolation import (
    IsolationSpec,
    build_container_command,
    cleanup_step_temp_dir,
    create_step_temp_dir,
    resolve_isolation_spec,
    stop_container_force,
)
from app.modules.automation.runner_utils import (
    build_sanitized_env,
    collect_workspace_artifacts,
    flush_complete_lines,
    make_preexec_limits,
    mask_sensitive_text,
    read_available_bytes,
    terminate_process_tree,
    write_masked_log_line,
)
from app.modules.automation.workspace import validate_subpath_within_workspace

__all__ = [
    "StepExecutionResult",
    "build_sanitized_env",
    "build_step_log_storage_path",
    "collect_workspace_artifacts",
    "mask_sensitive_text",
    "run_local_command",
    "terminate_process_tree",
]


@dataclass(slots=True)
class StepExecutionResult:
    """真实步骤执行结果（明确标注实际隔离模式与网络隔离级别）。"""

    status: str  # succeeded / failed / cancelled / timed_out
    exit_code: int | None
    pid: int | None
    started_at: datetime
    finished_at: datetime
    duration_ms: int
    log_storage_path: str
    log_size_bytes: int
    log_sha256: str
    output_vars: dict[str, str] = field(default_factory=dict)
    error_message: str = ""
    isolation_mode: str = "restricted_subprocess"
    network_isolation_level: str = "host_default"
    network_isolation_note: str = ""


def build_step_log_storage_path(project_id: int, run_id: int, step_key: str) -> str:
    """生成单步骤实时日志的确定性相对存储路径，供步骤启动时即刻落库并开放实时查询。"""
    safe_step = "".join(ch for ch in step_key if ch.isalnum() or ch in {"_", "-"}) or "step"
    return (Path(f"project_{project_id}") / "log" / f"run_{run_id}_{safe_step}.log").as_posix()


def _prepare_log_file(project_id: int, run_id: int, step_key: str) -> tuple[Path, Path]:
    rel_log_path = Path(build_step_log_storage_path(project_id, run_id, step_key))
    storage_root = get_storage_root()
    abs_log_path = (storage_root / rel_log_path).resolve()
    if not str(abs_log_path).startswith(str(storage_root)):
        raise ValueError("非法日志文件路径")
    abs_log_path.parent.mkdir(parents=True, exist_ok=True)
    return rel_log_path, abs_log_path


def _build_inner_command(command: str | list[str]) -> list[str]:
    if isinstance(command, list):
        return list(command)
    if not any(tok in command for tok in ("&&", "||", "|", ";", ">", "<", "$(", "`", "\n")):
        return shlex.split(command)
    return ["/bin/sh", "-c", command]


def _drain_stream_eof(
    stdout_fd: int, pending_line: str, decoder: codecs.IncrementalDecoder,
    emit_line: Callable[[str], int], log_fp: BinaryIO,
) -> tuple[str, int]:
    raw_chunk, _ = read_available_bytes(stdout_fd)
    if raw_chunk:
        pending_line += decoder.decode(raw_chunk)
    pending_line += decoder.decode(b"", final=True)
    return flush_complete_lines(pending_line, flush_tail=True, write_line_fn=emit_line, log_fp=log_fp)


def _poll_stream_chunk(
    sel: selectors.BaseSelector, proc: subprocess.Popen[bytes], stdout_fd: int,
    pending_line: str, decoder: codecs.IncrementalDecoder, emit_line: Callable[[str], int], log_fp: BinaryIO,
) -> tuple[str, int, bool]:
    if sel.select(timeout=0.1):
        raw_chunk, eof = read_available_bytes(stdout_fd)
        if raw_chunk:
            pending_line += decoder.decode(raw_chunk)
            pending_line, delta = flush_complete_lines(pending_line, flush_tail=False, write_line_fn=emit_line, log_fp=log_fp)
            return pending_line, delta, eof
        return pending_line, 0, eof
    return pending_line, 0, proc.poll() is not None


def _stream_process_output(
    proc: subprocess.Popen[bytes], *, log_fp: BinaryIO, hasher: Any, secret_values: list[str],
    output_vars: dict[str, str], timeout_seconds: int, t0: float,
    is_cancelled: Callable[[], bool] | None, on_heartbeat: Callable[[], None] | None, terminate_fn: Callable[[], None],
) -> tuple[int | None, bool, bool, int]:
    """非阻塞轮询读取子进程输出，避免无换行进度输出阻塞心跳、取消与超时检测。"""
    sel = selectors.DefaultSelector()
    assert proc.stdout is not None
    stdout_fd = proc.stdout.fileno()
    os.set_blocking(stdout_fd, False)
    sel.register(stdout_fd, selectors.EVENT_READ)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    cancelled_flag, timed_out_flag, written_bytes, pending_line = False, False, 0, ""
    last_hb = last_partial_flush = time.monotonic()
    secret_guard_len = max((len(s) - 1 for s in secret_values if len(s) >= 4), default=0)

    def _emit(line: str) -> int:
        return write_masked_log_line(line, secret_values=secret_values, output_vars=output_vars, log_fp=log_fp, hasher=hasher)

    try:
        while True:
            now_mono = time.monotonic()
            if is_cancelled and is_cancelled():
                cancelled_flag = True
                terminate_fn()
                break
            if now_mono - t0 > timeout_seconds:
                timed_out_flag = True
                terminate_fn()
                break
            if on_heartbeat and (now_mono - last_hb >= 2.0):
                on_heartbeat()
                last_hb = now_mono

            pending_line, delta, eof = _poll_stream_chunk(sel, proc, stdout_fd, pending_line, decoder, _emit, log_fp)
            written_bytes += delta
            if pending_line and not eof and (now_mono - last_partial_flush >= 0.5):
                pending_line, delta = flush_complete_lines(
                    pending_line, flush_tail=False, flush_partial=True,
                    secret_guard_len=secret_guard_len, write_line_fn=_emit, log_fp=log_fp,
                )
                written_bytes += delta
                last_partial_flush = now_mono
            if eof:
                pending_line, delta = _drain_stream_eof(stdout_fd, pending_line, decoder, _emit, log_fp)
                written_bytes += delta
                break
        exit_code = proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        terminate_fn()
        exit_code = proc.poll()
    finally:
        sel.close()
        if proc.stdout:
            proc.stdout.close()
    return exit_code, cancelled_flag, timed_out_flag, written_bytes


def _resolve_step_status(
    *, exit_code: int | None, cancelled: bool, timed_out: bool, timeout_seconds: int
) -> tuple[str, str]:
    if cancelled:
        return "cancelled", "步骤收到取消指令，执行进程与隔离环境已终止"
    if timed_out:
        return "timed_out", f"步骤执行超过超时限制（{timeout_seconds}s），执行进程与隔离环境已终止"
    if exit_code == 0:
        return "succeeded", ""
    return "failed", f"命令退出码非零（exit_code={exit_code}）"


def _spawn_step_process(
    *,
    isolation: IsolationSpec,
    inner_args: list[str],
    workspace_root: Path,
    working_subpath: str,
    cwd: Path,
    step_tmp_dir: Path,
    env: dict[str, str],
    network_policy: str,
    max_cpu_seconds: int | None,
    max_memory_mb: int | None,
) -> subprocess.Popen[bytes]:
    if isolation.isolation_mode == "container":
        docker_cmd = build_container_command(
            spec=isolation,
            workspace_root=workspace_root,
            working_subpath=working_subpath,
            step_tmp_dir=step_tmp_dir,
            env=env,
            inner_args=inner_args,
            network_policy=network_policy,
        )
        return subprocess.Popen(
            docker_cmd, cwd=str(cwd), shell=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=False, bufsize=0, start_new_session=True,
        )

    preexec = make_preexec_limits(max_cpu_seconds, max_memory_mb) if (max_cpu_seconds and max_cpu_seconds > 0) else None
    return subprocess.Popen(
        inner_args, cwd=str(cwd), env=env, shell=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=False, bufsize=0, start_new_session=True, preexec_fn=preexec,
    )


def _execute_and_log_step(
    *,
    proc: subprocess.Popen[bytes],
    rel_log_path: Path,
    abs_log_path: Path,
    started_at: datetime,
    step_key: str,
    cwd: Path,
    isolation: IsolationSpec,
    secret_values: list[str],
    timeout_seconds: int,
    t0: float,
    is_cancelled: Callable[[], bool] | None,
    on_heartbeat: Callable[[], None] | None,
    terminate_fn: Callable[[], None],
    cancel_state: list[bool],
) -> StepExecutionResult:
    output_vars: dict[str, str] = {}
    hasher = hashlib.sha256()
    with abs_log_path.open("wb") as log_fp:
        header = (
            f"[{started_at.isoformat()}] STEP={step_key} PID={proc.pid} CWD={cwd} "
            f"ISOLATION={isolation.isolation_mode} NET_LEVEL={isolation.network_isolation_level}\n"
        ).encode()
        log_fp.write(header)
        log_fp.flush()
        hasher.update(header)
        total_bytes = len(header)

        exit_code, stream_cancelled, timed_out_flag, streamed = _stream_process_output(
            proc,
            log_fp=log_fp,
            hasher=hasher,
            secret_values=secret_values,
            output_vars=output_vars,
            timeout_seconds=timeout_seconds,
            t0=t0,
            is_cancelled=is_cancelled,
            on_heartbeat=on_heartbeat,
            terminate_fn=terminate_fn,
        )
        total_bytes += streamed
        finished_at = datetime.now(UTC)
        duration_ms = max(1, int((time.monotonic() - t0) * 1000))
        status, err_msg = _resolve_step_status(
            exit_code=exit_code,
            cancelled=(cancel_state[0] or stream_cancelled) and not timed_out_flag,
            timed_out=timed_out_flag,
            timeout_seconds=timeout_seconds,
        )
        footer = f"[{finished_at.isoformat()}] EXIT_CODE={exit_code} STATUS={status} DURATION_MS={duration_ms}\n".encode()
        log_fp.write(footer)
        log_fp.flush()
        hasher.update(footer)
        total_bytes += len(footer)

    return StepExecutionResult(
        status=status,
        exit_code=exit_code,
        pid=proc.pid,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        log_storage_path=rel_log_path.as_posix(),
        log_size_bytes=total_bytes,
        log_sha256=hasher.hexdigest(),
        output_vars=output_vars,
        error_message=err_msg,
        isolation_mode=isolation.isolation_mode,
        network_isolation_level=isolation.network_isolation_level,
        network_isolation_note=isolation.network_isolation_note,
    )


def run_local_command(
    *,
    command: str | list[str],
    workspace_root: Path,
    working_subpath: str = "",
    env: dict[str, str],
    secret_values: list[str],
    project_id: int,
    run_id: int,
    step_key: str,
    timeout_seconds: int = 300,
    max_cpu_seconds: int | None = None,
    max_memory_mb: int | None = None,
    runtime_config: dict[str, Any] | None = None,
    network_policy: str = "default",
    is_cancelled: Callable[[], bool] | None = None,
    on_pid: Callable[[int], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    register_cancel_hook: Callable[[Callable[[], None]], None] | None = None,
) -> StepExecutionResult:
    """在授权工作区目录内启动受限容器或受限子进程，实时落盘脱敏日志并回收临时资源。"""
    cwd = validate_subpath_within_workspace(workspace_root, working_subpath)
    if not cwd.exists() or not cwd.is_dir():
        raise ValueError(f"步骤工作目录不存在：{cwd}")

    rel_log_path, abs_log_path = _prepare_log_file(project_id, run_id, step_key)
    isolation = resolve_isolation_spec(
        runtime_config=runtime_config,
        network_policy=network_policy,
        max_memory_mb=max_memory_mb,
        step_key=step_key,
        run_id=run_id,
    )
    step_tmp_dir = create_step_temp_dir(run_id, step_key)
    started_at, t0, cancel_state = datetime.now(UTC), time.monotonic(), [False]
    try:
        proc = _spawn_step_process(
            isolation=isolation,
            inner_args=_build_inner_command(command),
            workspace_root=workspace_root,
            working_subpath=working_subpath,
            cwd=cwd,
            step_tmp_dir=step_tmp_dir,
            env=env,
            network_policy=network_policy,
            max_cpu_seconds=max_cpu_seconds,
            max_memory_mb=max_memory_mb,
        )
        if on_pid:
            on_pid(proc.pid)

        def _terminate_step() -> None:
            cancel_state[0] = True
            if isolation.container_name:
                stop_container_force(isolation.container_name)
            terminate_process_tree(proc.pid)

        if register_cancel_hook:
            register_cancel_hook(_terminate_step)

        try:
            return _execute_and_log_step(
                proc=proc, rel_log_path=rel_log_path, abs_log_path=abs_log_path, started_at=started_at,
                step_key=step_key, cwd=cwd, isolation=isolation, secret_values=secret_values,
                timeout_seconds=timeout_seconds, t0=t0, is_cancelled=is_cancelled,
                on_heartbeat=on_heartbeat, terminate_fn=_terminate_step, cancel_state=cancel_state,
            )
        except BaseException:
            _terminate_step()
            raise
    finally:
        cleanup_step_temp_dir(step_tmp_dir)
