"""平台唯一可复用的 HTTP 执行内核（基于 HTTPX 连接池 + SSRF GuardedTransport）。

供接口在线调试、接口自动化、业务场景、契约测试、数据工厂造数和安全测试共同调用。
核心保障：
1. 连接池复用（受控直连池与 SSRF 防护池隔离，禁止跟随重定向、忽略环境代理）；
2. 项目授权目标校验（AuthorizedTarget）与 DNS Pinning SSRF 防护；
3. 完整支持 JSON / Form / Multipart（含文件上传）/ Raw 及常见 HTTP 方法；
4. 凭据安全注入（Fernet 解密）与执行日志/快照全自动脱敏；
5. 非幂等接口（POST/PATCH 或 is_idempotent=False）严禁自动重试；
6. 统一错误归一化与结构化执行日志。
"""
from __future__ import annotations

import base64
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, GuardedTransport
from app.core.redaction import collect_potential_secrets, redact_sensitive_text, redact_url
from app.modules.api_testing.template_renderer import (
    apply_auth_config,
    load_project_credentials,
    redact_secrets,
    render_template,
    resolve_path_params,
)
from app.modules.projects.models import AuthorizedTarget

IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
RETRYABLE_STATUS_CODES = {502, 503, 504}
DEFAULT_POOL_LIMITS = httpx.Limits(max_connections=50, max_keepalive_connections=20, keepalive_expiry=30.0)


@dataclass
class HttpExecutionRequest:
    """统一 HTTP 执行请求结构。"""

    project_id: int
    method: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    query_params: dict[str, Any] = field(default_factory=dict)
    path_params: dict[str, Any] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    auth_config: dict[str, Any] = field(default_factory=dict)
    body_type: str = "none"  # none / json / form / multipart / raw
    body_content: Any = None
    files: list[dict[str, Any]] = field(default_factory=list)
    variables: dict[str, Any] = field(default_factory=dict)
    timeout_seconds: float = 15.0
    is_idempotent: bool = True
    max_retries: int = 0


@dataclass
class HttpExecutionResult:
    """统一 HTTP 执行返回结构（含脱敏快照与结构化执行日志）。"""

    method: str
    resolved_url: str
    status_code: int
    headers: dict[str, str]
    text: str
    json_body: Any
    duration_ms: int
    attempts: int
    authorized_target: bool
    request_snapshot: dict[str, Any]
    execution_logs: list[dict[str, Any]]


def is_url_authorized(db: Session, project_id: int, url: str) -> bool:
    """校验出站 URL 是否命中项目 authorized_targets 白名单。"""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    match = db.scalar(
        select(AuthorizedTarget.id).where(
            AuthorizedTarget.project_id == project_id,
            AuthorizedTarget.scheme == scheme,
            AuthorizedTarget.host == host,
            AuthorizedTarget.port == port,
        )
    )
    return match is not None


class _HttpPoolManager:
    """进程级 HTTPX 连接池管理器（分离受控直连池与 SSRF GuardedTransport 池）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._authorized_client: httpx.Client | None = None
        self._guarded_client: httpx.Client | None = None

    def get_client(self, *, authorized: bool) -> httpx.Client:
        with self._lock:
            if authorized:
                if self._authorized_client is None or self._authorized_client.is_closed:
                    self._authorized_client = httpx.Client(
                        limits=DEFAULT_POOL_LIMITS,
                        follow_redirects=False,
                        trust_env=False,
                    )
                return self._authorized_client
            if self._guarded_client is None or self._guarded_client.is_closed:
                self._guarded_client = httpx.Client(
                    transport=GuardedTransport(),
                    limits=DEFAULT_POOL_LIMITS,
                    follow_redirects=False,
                    trust_env=False,
                )
            return self._guarded_client

    def close_all(self) -> None:
        with self._lock:
            if self._authorized_client and not self._authorized_client.is_closed:
                self._authorized_client.close()
                self._authorized_client = None
            if self._guarded_client and not self._guarded_client.is_closed:
                self._guarded_client.close()
                self._guarded_client = None


_POOL_MANAGER = _HttpPoolManager()


def _make_upload_tuple(spec: dict[str, Any], field_name: str) -> tuple[str, tuple[str, bytes, str]]:
    """构造 httpx multipart 文件上传元组。"""
    return (
        field_name,
        (
            str(spec.get("filename") or "upload.bin"),
            _decode_upload_bytes(spec),
            str(spec.get("content_type") or "application/octet-stream"),
        ),
    )


def _prepare_body_kwargs(
    body_type: str,
    body_content: Any,
    files_spec: list[dict[str, Any]],
) -> dict[str, Any]:
    """按 body_type 构造 httpx 请求体参数（支持 JSON / Form / Multipart 文件上传 / Raw）。"""
    kwargs: dict[str, Any] = {}
    btype = (body_type or "none").lower()

    if btype == "json" and body_content is not None:
        kwargs["json"] = body_content
    elif btype == "form" and isinstance(body_content, dict):
        kwargs["data"] = body_content
    elif btype == "raw" and body_content is not None:
        kwargs["content"] = body_content if isinstance(body_content, bytes) else str(body_content).encode()
    elif btype == "multipart" or files_spec:
        form_data: dict[str, str] = {}
        multipart_files: list[tuple[str, tuple[str, bytes, str]]] = []
        if isinstance(body_content, dict):
            form_data.update({str(k): str(v) for k, v in body_content.items()})
        elif isinstance(body_content, list):
            for item in body_content:
                if not isinstance(item, dict):
                    continue
                fname = str(item.get("name") or "file")
                if item.get("type") == "file":
                    multipart_files.append(_make_upload_tuple(item, fname))
                else:
                    form_data[fname] = str(item.get("value", ""))
        for fitem in files_spec:
            fname = str(fitem.get("field_name") or fitem.get("name") or "file")
            multipart_files.append(_make_upload_tuple(fitem, fname))
        if form_data:
            kwargs["data"] = form_data
        if multipart_files:
            kwargs["files"] = multipart_files
    return kwargs


def _decode_upload_bytes(spec: dict[str, Any]) -> bytes:
    if spec.get("content_base64"):
        return base64.b64decode(str(spec["content_base64"]))
    content = spec.get("content", "")
    return content if isinstance(content, bytes) else str(content).encode()


def _normalize_http_error(exc: Exception, *, secrets_plain: list[str] | None = None) -> AppError:
    """将底层传输异常归一化为统一平台错误码，并彻底脱敏异常中的 URL 凭据与敏感参数。"""
    detail = redact_sensitive_text(str(exc), known_secrets=secrets_plain)
    if isinstance(exc, BlockedDestinationError):
        return AppError(403, "SSRF_BLOCKED", detail)
    if isinstance(exc, httpx.TimeoutException):
        return AppError(504, "HTTP_TIMEOUT", f"目标接口响应超时：{detail}")
    if isinstance(exc, httpx.ConnectError):
        return AppError(502, "HTTP_CONNECT_ERROR", f"无法连接目标主机：{detail}")
    if isinstance(exc, httpx.RemoteProtocolError):
        return AppError(502, "HTTP_PROTOCOL_ERROR", f"目标接口协议异常：{detail}")
    return AppError(502, "OUTBOUND_HTTP_ERROR", f"请求执行失败：{detail}")


def _prepare_execution_context(
    db: Session,
    req: HttpExecutionRequest,
) -> tuple[str, str, dict[str, str], dict[str, Any], Any, dict[str, Any], list[str], bool, int]:
    """解析凭据、渲染请求模板、注入鉴权并生成 httpx 请求参数与重试策略。"""
    method = req.method.upper()
    cred_vars, secrets_plain = load_project_credentials(
        db,
        req.project_id,
        referenced_objects=[req.url, req.headers, req.query_params, req.path_params, req.cookies, req.body_content, req.auth_config],
    )
    merged_vars = {**req.variables, **cred_vars}

    rendered_url = str(render_template(req.url, merged_vars))
    resolved_url = resolve_path_params(rendered_url, req.path_params, merged_vars)
    resolved_headers = {str(k): str(v) for k, v in (render_template(req.headers, merged_vars) or {}).items()}
    resolved_query: dict[str, Any] = render_template(req.query_params, merged_vars) or {}
    resolved_cookies = {str(k): str(v) for k, v in (render_template(req.cookies, merged_vars) or {}).items()}
    resolved_body = render_template(req.body_content, merged_vars)

    apply_auth_config(
        req.auth_config,
        headers=resolved_headers,
        query_params=resolved_query,
        variables=merged_vars,
        secrets_plain=secrets_plain,
        db=db,
        project_id=req.project_id,
    )
    secrets_plain.extend(
        collect_potential_secrets(
            [resolved_url, resolved_headers, resolved_query, resolved_cookies, resolved_body],
            strict_header_mode=True,
        )
    )

    authorized = is_url_authorized(db, req.project_id, resolved_url)
    safe_retries = req.max_retries if (req.is_idempotent and method in IDEMPOTENT_METHODS) else 0
    safe_retries = min(max(safe_retries, 0), 3)

    body_kwargs = _prepare_body_kwargs(req.body_type, resolved_body, req.files)
    req_kwargs: dict[str, Any] = {
        "headers": resolved_headers,
        "params": resolved_query,
        "timeout": req.timeout_seconds,
        **body_kwargs,
    }
    if resolved_cookies:
        req_kwargs["cookies"] = resolved_cookies
    return method, resolved_url, resolved_headers, resolved_query, resolved_body, req_kwargs, secrets_plain, authorized, safe_retries


def _build_execution_result(
    req: HttpExecutionRequest,
    *,
    method: str,
    resolved_url: str,
    resolved_headers: dict[str, str],
    resolved_query: dict[str, Any],
    resolved_body: Any,
    resp: httpx.Response,
    elapsed_ms: int,
    attempt: int,
    authorized: bool,
    secrets_plain: list[str],
    execution_logs: list[dict[str, Any]],
) -> HttpExecutionResult:
    """将 httpx 响应封装为脱敏后的统一 HttpExecutionResult。"""
    resp_json: Any = None
    try:
        resp_json = resp.json()
    except ValueError:
        pass

    snapshot = redact_secrets(
        {
            "method": method,
            "url": resolved_url,
            "headers": resolved_headers,
            "query": resolved_query,
            "body_type": req.body_type,
            "body": resolved_body if req.body_type != "multipart" else f"<multipart:{len(req.files)} files>",
        },
        secrets_plain,
    )
    return HttpExecutionResult(
        method=method,
        resolved_url=str(redact_secrets(resolved_url, secrets_plain)),
        status_code=resp.status_code,
        headers=dict(resp.headers),
        text=resp.text,
        json_body=resp_json,
        duration_ms=elapsed_ms,
        attempts=attempt,
        authorized_target=authorized,
        request_snapshot=snapshot,
        execution_logs=execution_logs,
    )


class HttpExecutionKernel:
    """平台唯一 HTTP 执行内核（统一入口）。"""

    @staticmethod
    def execute(db: Session, req: HttpExecutionRequest, *, client_override: httpx.Client | None = None) -> HttpExecutionResult:
        method, resolved_url, resolved_headers, resolved_query, resolved_body, req_kwargs, secrets_plain, authorized, safe_retries = (
            _prepare_execution_context(db, req)
        )
        client = client_override or _POOL_MANAGER.get_client(authorized=authorized)
        execution_logs: list[dict[str, Any]] = []
        last_exc: Exception | None = None

        for attempt in range(1, safe_retries + 2):
            start = time.perf_counter()
            try:
                resp = client.request(method, resolved_url, **req_kwargs)
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                execution_logs.append(
                    {
                        "attempt": attempt,
                        "method": method,
                        "url": redact_secrets(redact_url(resolved_url), secrets_plain),
                        "status_code": resp.status_code,
                        "duration_ms": elapsed_ms,
                        "authorized_target": authorized,
                    }
                )
                if resp.status_code in RETRYABLE_STATUS_CODES and attempt <= safe_retries:
                    continue
                return _build_execution_result(
                    req,
                    method=method,
                    resolved_url=resolved_url,
                    resolved_headers=resolved_headers,
                    resolved_query=resolved_query,
                    resolved_body=resolved_body,
                    resp=resp,
                    elapsed_ms=elapsed_ms,
                    attempt=attempt,
                    authorized=authorized,
                    secrets_plain=secrets_plain,
                    execution_logs=execution_logs,
                )
            except BlockedDestinationError as exc:
                err = _normalize_http_error(exc, secrets_plain=secrets_plain)
                execution_logs.append({"attempt": attempt, "error_code": "SSRF_BLOCKED", "message": err.message})
                raise err from exc
            except httpx.HTTPError as exc:
                elapsed_ms = int((time.perf_counter() - start) * 1000)
                last_exc = exc
                err = _normalize_http_error(exc, secrets_plain=secrets_plain)
                execution_logs.append(
                    {"attempt": attempt, "error_code": err.code, "message": err.message, "duration_ms": elapsed_ms}
                )
                if attempt > safe_retries:
                    raise err from exc

        raise _normalize_http_error(last_exc or RuntimeError("未知 HTTP 执行异常"), secrets_plain=secrets_plain)


def send_controlled_http_request(
    db: Session, *, project_id: int, method: str, url: str, headers: dict[str, str], params: dict[str, Any],
    body_type: str, body_content: Any, timeout_seconds: float = 15.0, is_idempotent: bool = True,
    max_retries: int = 0, path_params: dict[str, Any] | None = None, cookies: dict[str, str] | None = None,
    auth_config: dict[str, Any] | None = None, files: list[dict[str, Any]] | None = None,
) -> tuple[int, dict[str, str], str, Any, int]:
    """向后兼容的统一 HTTP 执行便捷入口（供 test_management 等上游模块无感复用）。"""
    result = HttpExecutionKernel.execute(
        db,
        HttpExecutionRequest(
            project_id=project_id, method=method, url=url, headers=headers, query_params=params,
            path_params=path_params or {}, cookies=cookies or {}, auth_config=auth_config or {},
            body_type=body_type, body_content=body_content, files=files or [],
            timeout_seconds=timeout_seconds, is_idempotent=is_idempotent, max_retries=max_retries,
        ),
    )
    return result.status_code, result.headers, result.text, result.json_body, result.duration_ms
