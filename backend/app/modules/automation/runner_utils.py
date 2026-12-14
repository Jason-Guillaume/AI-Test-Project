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
_KEY_HINTS = ("pass", "secret", "token", "api", "private", "credential", "auth", "bearer")
_SENSITIVE_PREFIXES = (
    "password", "passwd", "secret", "token", "api_key", "api-key", "apikey",
    "private_key", "private-key", "credential", "authorization", "bearer",
)
_TRAILING_WORD_RE = re.compile(r"[a-z_-]+$")
_SECRET_LINE = re.compile(
    r"""(?i)(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|credential|authorization)["']?(?:[:=]|\s)|bearer\s"""
)
_MASK = "***MASKED***"
_MAX_LINE = 65536
_MAX_LOG = 64 * 1024 * 1024


def mask_sensitive_text(text: str, secret_values: list[str] | None = None) -> str:
    """在原文上合并重叠密钥区间，避免替换前一个值后漏掉后一个值的尾部。"""
    spans = []
    for secret in set(secret_values or []):
        for part in secret.split("\n"):
            if not part:
                continue
            start = text.find(part)
            while start >= 0:
                spans.append((start, start + len(part)))
                if len(spans) > 4096:
                    return _MASK + ("\n" if text.endswith("\n") else "")
                start = text.find(part, start + 1)
    lowered = text.lower()
    if not text.isascii() or any(hint in lowered for hint in _KEY_HINTS):
        cursor = 0
        while match := _SECRET_LINE.search(text, cursor):
            end = text.find("\n", match.end())
            cursor = len(text) if end < 0 else end
            spans.append((match.start(), cursor))
    if not spans:
        return text
    pieces = []
    cursor = 0
    for start, end in sorted(spans):
        if start >= cursor:
            pieces.extend((text[cursor:start], _MASK))
        cursor = max(cursor, end)
    return "".join([*pieces, text[cursor:]])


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
    for _ in range(16):
        try:
            data = os.read(fd, 4096)
        except BlockingIOError:
            return b"".join(chunks), False
        if not data:
            return b"".join(chunks), True
        chunks.append(data)
        if len(data) < 4096:
            return b"".join(chunks), False
    return b"".join(chunks), False


class RunnerLogStream:
    """仅提交完整的输出指令。超长行整行抑制，后续片段丢弃至换行。"""

    def __init__(
        self, log_fp: BinaryIO, hasher: Any, secrets: list[str], outputs: dict[str, str],
        *, max_log_bytes: int = _MAX_LOG,
    ):
        self.fp = log_fp
        self.hasher = hasher
        self.secrets = secrets
        self.outputs = outputs
        self.max_log_bytes = max(128, max_log_bytes)
        self.context = self.pending = ""
        self.discard = self.partial = self.truncated = self.full = False
        self.written = 0

    def _write(self, text: str) -> None:
        if self.full:
            return
        raw = text.encode()
        notice = "\n[已达到日志大小限制，后续日志省略]\n".encode()
        if self.written + len(raw) > max(len(notice), self.max_log_bytes - len(notice)):
            raw = notice
            self.truncated = self.full = True
        self.fp.write(raw)
        self.hasher.update(raw)
        self.written += len(raw)

    def _line(self, line: str, complete: bool) -> None:
        clean = mask_sensitive_text(self.context + line, self.secrets)
        if self.context:
            clean = clean[len(self.context):] if clean.startswith(self.context) else _MASK + "\n"
        match = _OUTPUT_VAR_PATTERN.fullmatch(line.rstrip("\r\n")) if not self.partial else None
        if match and any(marker in match[1].upper() for marker in _SENSITIVE_KEY_MARKERS):
            clean = _MASK + "\n"
        elif match and complete and clean == line and "\r" not in match[2] and _MASK not in line:
            self.outputs[match[1]] = match[2]
        self._write(clean)

    def feed(self, chunk: str, *, progress: bool = False, final: bool = False) -> None:
        """定时只提前刷出无敏感上下文的进度。保留可疑行直至换行或安全结束。"""
        lines = (self.pending + chunk).split("\n")
        self.pending = ""
        for index, line in enumerate(lines):
            complete = index < len(lines) - 1
            if len(line) > _MAX_LINE and not self.discard:
                self._write(_MASK + "[超长行已省略]\n")
                self.truncated = self.discard = True
            if not self.discard:
                if complete or final:
                    self._line(line + ("\n" if complete else ""), complete)
                elif progress and self._safe_progress(line):
                    self._write(line)
                    self.context = (self.context + line)[-32:]
                    self.partial = True
                else:
                    self.pending = line
            if complete:
                self.context = ""
                self.partial = self.discard = False
        self.fp.flush()

    def _safe_progress(self, line: str) -> bool:
        if not line or self.secrets or any(ch in line for ch in (":", "=", '"', "'")):
            return False
        combined = self.context + line
        if _SECRET_LINE.search(combined):
            return False
        lowered = combined.lower()
        if any(hint in lowered for hint in _KEY_HINTS):
            return False
        tail_match = _TRAILING_WORD_RE.search(lowered)
        if tail_match:
            word = tail_match.group(0)
            if any(prefix.startswith(word) for prefix in _SENSITIVE_PREFIXES):
                return False
        return True
