"""安全测试执行边界守卫、速率限制、脱敏、指纹去重与真实任务取消控制。"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.core.errors import AppError

_ACTIVE_SEC_LOCK = threading.Lock()
_ACTIVE_SEC_CANCELS: dict[int, threading.Event] = {}

_SENSITIVE_HEADER_KEYS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-csrf-token",
}

_SENSITIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1***REDACTED***"),
    (re.compile(r"(?i)(Basic\s+)[A-Za-z0-9+/=]+"), r"\1***REDACTED***"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "***JWT_REDACTED***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "***PRIVATE_KEY_REDACTED***"),
    (re.compile(r"(?i)(password|passwd|secret|api[_-]?key|access[_-]?token|private[_-]?key)\s*([=:])\s*['\"]?([^\s'\",;}{]{4,})['\"]?"), r"\1\2***REDACTED***"),
    (re.compile(r"(AKIA[0-9A-Z]{16})"), "***AWS_KEY_REDACTED***"),
    (re.compile(r"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "***GITHUB_TOKEN_REDACTED***"),
    (re.compile(r"(sk-[A-Za-z0-9]{20,})"), "***API_TOKEN_REDACTED***"),
]


class SecurityScanCancelledError(Exception):
    """安全扫描被人工取消时抛出。"""


class SecurityScanTimeoutError(Exception):
    """安全扫描超过时间预算时抛出。"""


class SecurityScopeViolationError(Exception):
    """安全扫描请求超出授权目标或路径白名单时抛出。"""


@dataclass
class ScanFindingCandidate:
    """扫描器产出的标准化待落库/去重安全发现。"""

    rule_id: str
    title: str
    risk_level: str  # critical / high / medium / low / info
    cwe_id: str
    url: str
    evidence: str
    remediation: str
    engine: str = "builtin"

    @property
    def fingerprint(self) -> str:
        parsed = urlparse(self.url)
        normalized_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.scheme else self.url
        raw = f"{self.rule_id}|{self.cwe_id}|{normalized_url}|{self.title}".lower()
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


@dataclass
class ScanExecutionGuard:
    """单次安全扫描的统一边界控制器（范围、限速、配额、超时、取消）。"""

    run_id: int
    allowed_scheme: str
    allowed_host: str
    allowed_port: int
    allowed_path_prefixes: list[str] = field(default_factory=lambda: ["/"])
    rate_limit_rps: float = 5.0
    max_requests: int = 50
    timeout_seconds: int = 120
    allow_mutating_requests: bool = False
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _deadline: float = field(init=False)
    _request_count: int = field(default=0, init=False)
    _last_request_ts: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        self._deadline = time.monotonic() + max(5, self.timeout_seconds)
        self.rate_limit_rps = max(0.5, min(float(self.rate_limit_rps), 20.0))
        self.max_requests = max(1, min(int(self.max_requests), 200))

    @property
    def request_count(self) -> int:
        return self._request_count

    def check_alive(self) -> None:
        """检查是否收到取消信号或已超时。"""
        if self.cancel_event.is_set():
            raise SecurityScanCancelledError("安全扫描已被人工取消")
        if time.monotonic() > self._deadline:
            raise SecurityScanTimeoutError(f"安全扫描超过最大时长限制（{self.timeout_seconds}s）")

    def acquire_request_slot(self, url: str, *, is_mutating: bool = False) -> None:
        """每次发出 HTTP 探测前校验目标范围、路径前缀、非生产变异保护、配额与速率限制。"""
        self.check_alive()
        if is_mutating and not self.allow_mutating_requests:
            raise SecurityScopeViolationError("当前扫描未获得非生产主动测试审批，禁止发送变异请求")

        parsed = urlparse(url)
        scheme = (parsed.scheme or "http").lower()
        host = (parsed.hostname or "").lower()
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"

        if (scheme, host, port) != (self.allowed_scheme, self.allowed_host, self.allowed_port):
            raise SecurityScopeViolationError(
                f"请求目标 {scheme}://{host}:{port} 超出本次授权范围 "
                f"{self.allowed_scheme}://{self.allowed_host}:{self.allowed_port}"
            )
        if self.allowed_path_prefixes and not any(path.startswith(prefix) for prefix in self.allowed_path_prefixes):
            raise SecurityScopeViolationError(f"请求路径 {path} 不在允许扫描的路径前缀白名单中")

        if self._request_count >= self.max_requests:
            raise SecurityScanTimeoutError(f"安全扫描已达到单次最大请求数上限（{self.max_requests}）")

        min_interval = 1.0 / self.rate_limit_rps
        now = time.monotonic()
        if self._last_request_ts > 0:
            wait = min_interval - (now - self._last_request_ts)
            if wait > 0:
                if self.cancel_event.wait(timeout=wait):
                    raise SecurityScanCancelledError("安全扫描在限速等待期间被人工取消")
        self._last_request_ts = time.monotonic()
        self._request_count += 1


def register_security_run(run_id: int) -> threading.Event:
    ev = threading.Event()
    with _ACTIVE_SEC_LOCK:
        _ACTIVE_SEC_CANCELS[run_id] = ev
    return ev


def unregister_security_run(run_id: int) -> None:
    with _ACTIVE_SEC_LOCK:
        _ACTIVE_SEC_CANCELS.pop(run_id, None)


def cancel_security_run(run_id: int) -> bool:
    with _ACTIVE_SEC_LOCK:
        ev = _ACTIVE_SEC_CANCELS.get(run_id)
        if ev is None:
            return False
        ev.set()
        return True


def list_active_security_run_ids() -> list[int]:
    with _ACTIVE_SEC_LOCK:
        return sorted(_ACTIVE_SEC_CANCELS.keys())


def redact_sensitive_text(text: str, max_len: int = 1200) -> str:
    """对响应片段、日志与安全证据执行统一敏感信息脱敏。"""
    cleaned = text or ""
    for pattern, repl in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if len(cleaned) > max_len:
        return cleaned[:max_len] + "...[truncated]"
    return cleaned


def redact_headers(headers: dict[str, Any]) -> dict[str, str]:
    """脱敏 HTTP 请求/响应头中的敏感字段。"""
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        if str(k).lower() in _SENSITIVE_HEADER_KEYS:
            out[str(k)] = "***REDACTED***"
        else:
            out[str(k)] = redact_sensitive_text(str(v), max_len=240)
    return out


def validate_active_scan_boundary(
    *,
    scan_mode: str,
    target_allow_active: bool,
    env_is_production: bool,
    options: dict[str, Any],
    require_approval: bool = True,
) -> None:
    """严格校验主动测试/变异请求的安全边界。"""
    if scan_mode != "active":
        return
    if not target_allow_active:
        raise AppError(403, "ACTIVE_SCAN_NOT_AUTHORIZED", "该目标未开启主动扫描授权（allow_active_scan=false）")
    if env_is_production:
        raise AppError(403, "PRODUCTION_ACTIVE_SCAN_FORBIDDEN", "生产环境禁止执行主动安全扫描与变异请求")
    if require_approval:
        approval = options.get("active_scan_approval")
        if not isinstance(approval, dict) or not approval.get("approved"):
            raise AppError(403, "ACTIVE_SCAN_APPROVAL_REQUIRED", "主动安全测试必须先完成人工审批方可执行")
