"""本地 Runner 通用辅助工具（敏感信息脱敏、最小权限环境变量、进程树终止、资源限制与产物采集）。"""
from __future__ import annotations

import os
import re
import resource
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

_OUTPUT_VAR_PATTERN = re.compile(r"^::set-output\s+name=([A-Za-z0-9_.-]+)::(.*)$")
_SENSITIVE_KEY_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "API_KEY", "PRIVATE_KEY", "CREDENTIAL", "AUTH")
_SECRET_LINE_PATTERNS = (
    re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*([^\s'\"&]+)"),
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._\-+/=]{8,})"),
)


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
    allow_host_keys = {
        "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER", "VIRTUAL_ENV", "PYTHONPATH", "PLAYWRIGHT_BROWSERS_PATH",
    }
    for k, v in os.environ.items():
        if k in allow_host_keys and not any(m in k.upper() for m in _SENSITIVE_KEY_MARKERS):
            safe_base[k] = v

    env = {**safe_base, **(base_env or {}), **(extra_env or {}), **(secret_env or {})}
    env.setdefault("PYTHONUNBUFFERED", "1")
    if network_policy == "offline":
        # 仅作为子进程模式的尽力代理限制，严格离线需通过容器隔离的 --network=none 实现
        env["HTTP_PROXY"] = "http://127.0.0.1:0"
        env["HTTPS_PROXY"] = "http://127.0.0.1:0"
        env["ALL_PROXY"] = "http://127.0.0.1:0"
        env["NO_PROXY"] = "localhost,127.0.0.1"

    secret_values = [str(v) for v in (secret_env or {}).values() if v]
    for k, v in env.items():
        if any(m in k.upper() for m in _SENSITIVE_KEY_MARKERS) and v:
            secret_values.append(str(v))
    return env, secret_values


def terminate_process_tree(pid: int | None, grace_seconds: float = 5.0) -> None:
    """真实终止以 pid 为首的整个进程组（SIGTERM -> 5s 宽限期 -> SIGKILL）。"""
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


def make_preexec_limits(max_cpu_seconds: int | None, max_memory_mb: int | None) -> Callable[[], None]:
    """在子进程内设置受控 CPU 资源限制（进程组隔离由 Popen(start_new_session=True) 保障）。"""
    def _preexec() -> None:
        if max_cpu_seconds and max_cpu_seconds > 0:
            try:
                _soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
                target = min(max_cpu_seconds, hard) if hard != resource.RLIM_INFINITY else max_cpu_seconds
                resource.setrlimit(resource.RLIMIT_CPU, (target, hard))
            except (ValueError, OSError):
                pass
        # 不在受限子进程模式设置 RLIMIT_AS：其限制虚拟地址空间而非物理 RSS，
        # 会导致 Chromium(V8 PartitionAlloc) / JVM 等运行时启动即触发 SIGTRAP/OOM；
        # 真实物理内存限制由容器隔离模式的 Docker cgroup (--memory) 强制保障。
        _ = max_memory_mb

    return _preexec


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


def read_available_bytes(fd: int) -> tuple[bytes, bool]:
    """非阻塞排空当前管道可读字节，返回 (已读字节, 是否到达 EOF)。"""
    chunks: list[bytes] = []
    while True:
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return b"".join(chunks), False
        if not data:
            return b"".join(chunks), True
        chunks.append(data)
        if len(data) < 4096:
            return b"".join(chunks), False


def write_masked_log_line(
    line: str,
    *,
    secret_values: list[str],
    output_vars: dict[str, str],
    log_fp: BinaryIO,
    hasher: Any,
) -> int:
    """脱敏写入单行日志并提取 ::set-output 输出变量。"""
    clean = mask_sensitive_text(line, secret_values)
    match_out = _OUTPUT_VAR_PATTERN.match(clean.strip())
    if match_out:
        output_vars[match_out.group(1)] = match_out.group(2)
    raw_bytes = clean.encode()
    log_fp.write(raw_bytes)
    hasher.update(raw_bytes)
    return len(raw_bytes)


def flush_complete_lines(
    pending: str,
    *,
    flush_tail: bool,
    flush_partial: bool = False,
    secret_guard_len: int = 0,
    write_line_fn: Callable[[str], int],
    log_fp: BinaryIO,
) -> tuple[str, int]:
    """将缓冲区中的完整行落盘；支持运行中定时刷出未换行实时进度（同时防密钥跨块截断）。"""
    if not pending:
        return "", 0
    written = 0
    lines = pending.splitlines(keepends=True)
    tail = ""
    if lines and not lines[-1].endswith("\n") and not flush_tail:
        tail = lines.pop()
    for line in lines:
        written += write_line_fn(line)
    if tail and not flush_tail:
        is_output_directive = tail.lstrip().startswith("::set-output")
        if len(tail) >= 65536:
            written += write_line_fn(tail)
            tail = ""
        elif flush_partial and not is_output_directive:
            keep = max(0, secret_guard_len)
            if len(tail) > keep:
                emit_part = tail[:-keep] if keep > 0 else tail
                tail = tail[-keep:] if keep > 0 else ""
                written += write_line_fn(emit_part)
    if written:
        log_fp.flush()
    return tail, written
