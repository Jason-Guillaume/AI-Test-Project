"""受限本地 Runner（真实子进程执行、进程树终止、实时日志增量脱敏、资源限制与产物采集）。

严禁在 FastAPI 请求线程中阻塞执行，严禁使用字符串拼接伪造执行结果或日志。
"""
from __future__ import annotations

import hashlib
import os
import re
import resource
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from app.core.storage import get_storage_root
from app.modules.automation.workspace import validate_subpath_within_workspace

# 敏感信息脱敏正则与关键字
_SENSITIVE_KEY_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "PRIVATE_KEY", "CREDENTIAL", "AUTH")
_SECRET_LINE_PATTERNS = (
    re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*([^\s'\"&]+)"),
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-+/=]{8,})"),
)
_OUTPUT_VAR_PATTERN = re.compile(r"^::set-output\s+name=([A-Za-z0-9_.-]+)::(.*)$")


def mask_sensitive_text(text: str, secret_values: list[str] | None = None) -> str:
    """对日志文本中的敏感凭证与明文密钥执行脱敏替换。"""
    masked = text
    for secret in secret_values or []:
        if secret and len(secret) >= 4:
            masked = masked.replace(secret, "***MASKED***")
    for pat in _SECRET_LINE_PATTERNS:
        masked = pat.sub(r"\1=***MASKED***", masked)
    return masked


def build_sanitized_env(
    base_env: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    secret_env: dict[str, str] | None = None,
    *,
    network_policy: str = "default",
) -> tuple[dict[str, str], list[str]]:
    """构造最小权限子进程环境变量，剔除宿主机敏感环境变量并收集待脱敏值。"""
    safe_base: dict[str, str] = {}
    allow_host_keys = {"PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "VIRTUAL_ENV", "PYTHONPATH"}
    for k, v in os.environ.items():
        if k in allow_host_keys and not any(m in k.upper() for m in _SENSITIVE_KEY_MARKERS):
            safe_base[k] = v

    env = {**safe_base, **(base_env or {}), **(extra_env or {}), **(secret_env or {})}
    env.setdefault("PYTHONUNBUFFERED", "1")
    if network_policy == "offline":
        # 离线网络策略：通过代理变量阻断常规出站 HTTP(S) 访问
        env["HTTP_PROXY"] = "http://127.0.0.1:0"
        env["HTTPS_PROXY"] = "http://127.0.0.1:0"
        env["ALL_PROXY"] = "http://127.0.0.1:0"
        env["NO_PROXY"] = "localhost,127.0.0.1"

    secret_values = [str(v) for v in (secret_env or {}).values() if v]
    for k, v in env.items():
        if any(m in k.upper() for m in _SENSITIVE_KEY_MARKERS) and v:
            secret_values.append(str(v))
    return env, secret_values


@dataclass(slots=True)
class StepExecutionResult:
    """真实子进程单步骤执行结果。"""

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


def terminate_process_tree(pid: int | None, grace_seconds: float = 2.0) -> None:
    """真实终止以 pid 为首的整个进程组（SIGTERM -> 宽限期 -> SIGKILL）。"""
    if not pid or pid <= 0:
        return
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        return
    except PermissionError:
        pgid = pid

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return

    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            break
        time.sleep(0.05)

    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _make_preexec_limits(max_cpu_seconds: int | None, max_memory_mb: int | None) -> Callable[[], None]:
    """在子进程内设置独立会话组（setsid）与受控资源限制。"""
    def _preexec() -> None:
        os.setsid()
        if max_cpu_seconds and max_cpu_seconds > 0:
            try:
                soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
                target = min(max_cpu_seconds, hard) if hard != resource.RLIM_INFINITY else max_cpu_seconds
                resource.setrlimit(resource.RLIMIT_CPU, (target, hard))
            except (ValueError, OSError):
                pass
        if max_memory_mb and max_memory_mb > 0 and hasattr(resource, "RLIMIT_AS"):
            try:
                limit_bytes = max_memory_mb * 1024 * 1024
                soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                if hard == resource.RLIM_INFINITY or limit_bytes <= hard:
                    resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, hard))
            except (ValueError, OSError):
                # macOS 上部分运行时对 RLIMIT_AS 有限制，优雅降级不阻断真实执行
                pass

    return _preexec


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
    is_cancelled: Callable[[], bool] | None = None,
    on_pid: Callable[[int], None] | None = None,
    on_heartbeat: Callable[[], None] | None = None,
    register_cancel_hook: Callable[[Callable[[], None]], None] | None = None,
) -> StepExecutionResult:
    """在授权工作区目录内真实启动子进程并实时落盘脱敏日志。"""
    cwd = validate_subpath_within_workspace(workspace_root, working_subpath)
    if not cwd.exists() or not cwd.is_dir():
        raise ValueError(f"步骤工作目录不存在：{cwd}")

    # 准备受控增量日志文件（存于 artifacts 受控根目录，便于实时 SSE 读取与分页下载）
    safe_step = "".join(ch for ch in step_key if ch.isalnum() or ch in {"_", "-"}) or "step"
    rel_log_path = Path(f"project_{project_id}") / "log" / f"run_{run_id}_{safe_step}.log"
    storage_root = get_storage_root()
    abs_log_path = (storage_root / rel_log_path).resolve()
    if not str(abs_log_path).startswith(str(storage_root)):
        raise ValueError("非法日志文件路径")
    abs_log_path.parent.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now(UTC)
    t0 = time.monotonic()

    if isinstance(command, list):
        popen_args: Any = command
        use_shell = False
    else:
        # 若命令不含 shell 复合控制符，拆分为参数列表直启进程，减少中间 shell 层
        if not any(tok in command for tok in ("&&", "||", "|", ";", ">", "<", "$(", "`", "\n")):
            popen_args = shlex.split(command)
            use_shell = False
        else:
            popen_args = ["/bin/sh", "-c", command]
            use_shell = False

    proc = subprocess.Popen(
        popen_args,
        cwd=str(cwd),
        env=env,
        shell=use_shell,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        preexec_fn=_make_preexec_limits(max_cpu_seconds, max_memory_mb),
    )

    if on_pid:
        on_pid(proc.pid)

    cancelled_flag = False
    timed_out_flag = False
    output_vars: dict[str, str] = {}

    def _kill_hook() -> None:
        nonlocal cancelled_flag
        cancelled_flag = True
        terminate_process_tree(proc.pid)

    if register_cancel_hook:
        register_cancel_hook(_kill_hook)

    hasher = hashlib.sha256()
    total_bytes = 0
    last_hb = time.monotonic()

    # 使用非阻塞轮询 + 行读取，确保超时和取消在毫秒级生效即使子进程不产生输出
    import selectors

    sel = selectors.DefaultSelector()
    assert proc.stdout is not None
    sel.register(proc.stdout, selectors.EVENT_READ)

    with abs_log_path.open("wb") as log_fp:
        header = f"[{started_at.isoformat()}] STEP={step_key} PID={proc.pid} CWD={cwd}\n".encode("utf-8")
        log_fp.write(header)
        log_fp.flush()
        hasher.update(header)
        total_bytes += len(header)

        try:
            while True:
                now_mono = time.monotonic()
                if is_cancelled and is_cancelled():
                    cancelled_flag = True
                    terminate_process_tree(proc.pid)
                    break
                if now_mono - t0 > timeout_seconds:
                    timed_out_flag = True
                    terminate_process_tree(proc.pid)
                    break
                if on_heartbeat and (now_mono - last_hb >= 2.0):
                    on_heartbeat()
                    last_hb = now_mono

                events = sel.select(timeout=0.1)
                if events:
                    line = proc.stdout.readline()
                    if line:
                        clean = mask_sensitive_text(line, secret_values)
                        m_out = _OUTPUT_VAR_PATTERN.match(clean.strip())
                        if m_out:
                            output_vars[m_out.group(1)] = m_out.group(2)
                        raw_bytes = clean.encode("utf-8")
                        log_fp.write(raw_bytes)
                        log_fp.flush()
                        hasher.update(raw_bytes)
                        total_bytes += len(raw_bytes)
                    elif proc.poll() is not None:
                        break
                elif proc.poll() is not None:
                    # 排空剩余输出
                    for rem in proc.stdout:
                        clean = mask_sensitive_text(rem, secret_values)
                        m_out = _OUTPUT_VAR_PATTERN.match(clean.strip())
                        if m_out:
                            output_vars[m_out.group(1)] = m_out.group(2)
                        raw_bytes = clean.encode("utf-8")
                        log_fp.write(raw_bytes)
                        hasher.update(raw_bytes)
                        total_bytes += len(raw_bytes)
                    log_fp.flush()
                    break

            exit_code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc.pid, grace_seconds=0.5)
            exit_code = proc.poll()
        finally:
            sel.close()
            if proc.stdout:
                proc.stdout.close()

        finished_at = datetime.now(UTC)
        duration_ms = max(1, int((time.monotonic() - t0) * 1000))

        if cancelled_flag:
            status = "cancelled"
            err_msg = "步骤收到取消指令，进程树已终止"
        elif timed_out_flag:
            status = "timed_out"
            err_msg = f"步骤执行超过超时限制（{timeout_seconds}s），进程树已终止"
        elif exit_code == 0:
            status = "succeeded"
            err_msg = ""
        else:
            status = "failed"
            err_msg = f"命令退出码非零（exit_code={exit_code}）"

        footer = f"[{finished_at.isoformat()}] EXIT_CODE={exit_code} STATUS={status} DURATION_MS={duration_ms}\n".encode("utf-8")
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
    )


def collect_workspace_artifacts(workspace_root: Path, globs: list[str]) -> list[Path]:
    """在授权工作区边界内按 glob 模式安全采集构建与测试产物文件。"""
    collected: list[Path] = []
    seen: set[Path] = set()
    for pattern in globs:
        if not pattern or Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            continue
        for p in workspace_root.glob(pattern):
            if p.is_file() and not p.is_symlink():
                resolved = p.resolve()
                try:
                    resolved.relative_to(workspace_root.resolve())
                except ValueError:
                    continue
                if resolved not in seen:
                    seen.add(resolved)
                    collected.append(resolved)
    return collected
