"""受控 Web 与接口安全检查器。

全部 HTTP 请求均复用 Agent 04 的 send_controlled_http_request 并经过 ScanExecutionGuard 管控，
覆盖：
1. HTTP 安全响应头检查；
2. TLS 协议与证书配置检查；
3. 身份认证与会话 Cookie 安全检查；
4. 接口访问权限检查；
5. 越权及项目隔离验证；
6. 输入校验与异常响应检查；
7. 敏感信息泄露检查。
"""
from __future__ import annotations

import re
import socket
import ssl
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

from sqlalchemy.orm import Session

from app.modules.api_testing.service import send_controlled_http_request
from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    redact_headers,
    redact_sensitive_text,
)

_LEAK_SIGNATURES: list[tuple[str, re.Pattern[str], str, str, str]] = [
    ("leak-private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "响应泄露私钥内容", "critical", "CWE-200"),
    ("leak-aws-key", re.compile(r"AKIA[0-9A-Z]{16}"), "响应泄露 AWS Access Key", "critical", "CWE-200"),
    ("leak-github-token", re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"), "响应泄露 GitHub Token", "high", "CWE-200"),
    ("leak-db-dsn", re.compile(r"(?i)(postgres(?:ql)?|mysql|redis|mongodb)://[^\s'\"<>]+:[^\s'\"<>]+@"), "响应泄露数据库连接串凭据", "high", "CWE-200"),
    ("leak-stacktrace", re.compile(r"(Traceback \(most recent call last\):|sqlalchemy\.exc\.|Exception in thread|at [a-zA-Z0-9_.$]+\([A-Za-z0-9_]+\.java:\d+\))"), "响应暴露内部异常堆栈", "medium", "CWE-209"),
]

_ERROR_EXPOSURE_RE = re.compile(
    r"(Traceback \(most recent call last\)|SQL syntax|syntax error at or near|ORA-\d{5}|pg_catalog|Werkzeug Debugger|Internal Server Error.*line \d+)",
    re.IGNORECASE,
)


def _controlled_call(
    db: Session,
    *,
    project_id: int,
    guard: ScanExecutionGuard,
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    body_type: str = "none",
    body_content: Any = None,
    is_mutating: bool = False,
    transcripts: list[dict[str, Any]],
) -> tuple[int, dict[str, str], str]:
    guard.acquire_request_slot(url, is_mutating=is_mutating)
    req_headers = dict(headers or {})
    status_code, resp_headers, resp_text, _, elapsed_ms = send_controlled_http_request(
        db,
        project_id=project_id,
        method=method,
        url=url,
        headers=req_headers,
        params=params or {},
        body_type=body_type,
        body_content=body_content,
        timeout_seconds=10.0,
        is_idempotent=not is_mutating,
        max_retries=0,
    )
    transcripts.append(
        {
            "method": method.upper(),
            "url": url,
            "status_code": status_code,
            "elapsed_ms": elapsed_ms,
            "request_headers": redact_headers(req_headers),
            "response_headers": redact_headers(resp_headers),
            "response_preview": redact_sensitive_text(resp_text, max_len=300),
        }
    )
    return status_code, resp_headers, resp_text


def run_headers_check(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    auth_headers: dict[str, str],
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    """HTTP 安全响应头与服务端指纹泄露检查。"""
    findings: list[ScanFindingCandidate] = []
    status_code, resp_headers, _ = _controlled_call(
        db, project_id=project_id, guard=guard, method="GET", url=base_url, headers=auth_headers, transcripts=transcripts
    )
    headers_lower = {k.lower(): v for k, v in resp_headers.items()}
    required = [
        ("x-content-type-options", "header-xcto", "缺少 X-Content-Type-Options 响应头", "low", "CWE-693", "建议返回 X-Content-Type-Options: nosniff"),
        ("x-frame-options", "header-xfo", "缺少 X-Frame-Options 防点击劫持头", "medium", "CWE-1021", "建议配置 X-Frame-Options: DENY 或 SAMEORIGIN"),
        ("content-security-policy", "header-csp", "缺少 Content-Security-Policy 策略头", "medium", "CWE-693", "建议配置最小权限 CSP 策略"),
        ("referrer-policy", "header-rp", "缺少 Referrer-Policy 响应头", "low", "CWE-200", "建议配置 Referrer-Policy: strict-origin-when-cross-origin"),
    ]
    if base_url.lower().startswith("https://"):
        required.append(
            ("strict-transport-security", "header-hsts", "HTTPS 站点缺少 Strict-Transport-Security 头", "medium", "CWE-319", "建议配置 Strict-Transport-Security: max-age=31536000; includeSubDomains")
        )
    for h_key, rule_id, title, risk, cwe, fix in required:
        if h_key not in headers_lower:
            findings.append(
                ScanFindingCandidate(
                    rule_id=rule_id,
                    title=title,
                    risk_level=risk,
                    cwe_id=cwe,
                    url=base_url,
                    evidence=f"HTTP {status_code} 响应未包含安全头 {h_key}",
                    remediation=fix,
                )
            )
    for banner_key in ("server", "x-powered-by"):
        val = headers_lower.get(banner_key, "")
        if val and any(ch.isdigit() for ch in val):
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"header-banner-{banner_key}",
                    title=f"响应头 {banner_key} 泄露组件版本信息",
                    risk_level="low",
                    cwe_id="CWE-200",
                    url=base_url,
                    evidence=f"{banner_key}: {redact_sensitive_text(val, 120)}",
                    remediation=f"建议移除或隐藏 {banner_key} 中的具体版本号",
                )
            )
    return findings


def run_tls_check(
    *,
    scheme: str,
    host: str,
    port: int,
    base_url: str,
    guard: ScanExecutionGuard,
) -> list[ScanFindingCandidate]:
    """TLS 协议版本与证书有效期检查。"""
    guard.check_alive()
    findings: list[ScanFindingCandidate] = []
    if scheme.lower() != "https":
        findings.append(
            ScanFindingCandidate(
                rule_id="tls-plaintext-http",
                title="目标站点使用明文 HTTP 而非 HTTPS 传输",
                risk_level="medium",
                cwe_id="CWE-319",
                url=base_url,
                evidence=f"目标协议为 {scheme}://{host}:{port}，传输层未启用 TLS 加密",
                remediation="建议在测试/生产前置网关启用 TLS 1.2+ 并强制跳转 HTTPS",
            )
        )
        return findings

    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=5.0) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                proto = ssock.version() or ""
                cert = ssock.getpeercert() or {}
                if proto in {"TLSv1", "TLSv1.1", "SSLv3"}:
                    findings.append(
                        ScanFindingCandidate(
                            rule_id="tls-weak-protocol",
                            title=f"检测到过时 TLS 协议版本：{proto}",
                            risk_level="high",
                            cwe_id="CWE-327",
                            url=base_url,
                            evidence=f"TLS 握手协商协议为 {proto}",
                            remediation="禁用 TLS 1.0/1.1，仅允许 TLS 1.2 与 TLS 1.3",
                        )
                    )
                not_after = cert.get("notAfter")
                if not_after:
                    exp = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
                    days_left = (exp - datetime.now(UTC)).days
                    if days_left < 15:
                        findings.append(
                            ScanFindingCandidate(
                                rule_id="tls-cert-expiring",
                                title="TLS 证书已过期或即将过期",
                                risk_level="high" if days_left < 0 else "medium",
                                cwe_id="CWE-295",
                                url=base_url,
                                evidence=f"证书到期时间：{not_after}（剩余 {days_left} 天）",
                                remediation="及时续期或轮换受信任 CA 签发的 TLS 证书",
                            )
                        )
    except ssl.SSLCertVerificationError as exc:
        findings.append(
            ScanFindingCandidate(
                rule_id="tls-cert-invalid",
                title="TLS 证书校验失败（自签名或域名不匹配）",
                risk_level="high",
                cwe_id="CWE-295",
                url=base_url,
                evidence=redact_sensitive_text(str(exc), 300),
                remediation="部署有效且域名匹配的受信任证书",
            )
        )
    except OSError as exc:
        findings.append(
            ScanFindingCandidate(
                rule_id="tls-handshake-error",
                title="TLS 握手检测失败",
                risk_level="info",
                cwe_id="CWE-295",
                url=base_url,
                evidence=redact_sensitive_text(str(exc), 300),
                remediation="检查目标端口 TLS 服务可达性与配置",
            )
        )
    return findings


def run_auth_session_check(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    options: dict[str, Any],
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    """身份认证与会话 Cookie 安全属性检查。"""
    findings: list[ScanFindingCandidate] = []
    probe_path = str(options.get("session_probe_path") or "/")
    url = urljoin(base_url, probe_path)
    status_code, resp_headers, _ = _controlled_call(
        db, project_id=project_id, guard=guard, method="GET", url=url, transcripts=transcripts
    )
    set_cookie = next((v for k, v in resp_headers.items() if k.lower() == "set-cookie"), "")
    if set_cookie:
        sc_lower = set_cookie.lower()
        cookie_name = set_cookie.split("=", 1)[0].strip()
        if "httponly" not in sc_lower:
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"cookie-httponly-{cookie_name}",
                    title=f"会话 Cookie '{cookie_name}' 缺少 HttpOnly 属性",
                    risk_level="medium",
                    cwe_id="CWE-1004",
                    url=url,
                    evidence=f"HTTP {status_code} Set-Cookie 未设置 HttpOnly（Cookie 名：{cookie_name}）",
                    remediation="为所有认证/会话 Cookie 启用 HttpOnly 属性，防止 XSS 窃取",
                )
            )
        if "samesite" not in sc_lower:
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"cookie-samesite-{cookie_name}",
                    title=f"会话 Cookie '{cookie_name}' 缺少 SameSite 属性",
                    risk_level="low",
                    cwe_id="CWE-352",
                    url=url,
                    evidence=f"HTTP {status_code} Set-Cookie 未设置 SameSite（Cookie 名：{cookie_name}）",
                    remediation="建议配置 SameSite=Lax 或 SameSite=Strict 防护 CSRF",
                )
            )
        if url.lower().startswith("https://") and "secure" not in sc_lower:
            findings.append(
                ScanFindingCandidate(
                    rule_id=f"cookie-secure-{cookie_name}",
                    title=f"HTTPS 会话 Cookie '{cookie_name}' 缺少 Secure 属性",
                    risk_level="medium",
                    cwe_id="CWE-614",
                    url=url,
                    evidence=f"HTTPS 响应下 Cookie '{cookie_name}' 缺少 Secure 标记",
                    remediation="为 HTTPS 站点的所有会话 Cookie 启用 Secure 属性",
                )
            )
    return findings


def run_access_control_and_isolation_checks(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    auth_headers: dict[str, str],
    options: dict[str, Any],
    check_access: bool,
    check_isolation: bool,
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    """接口访问权限检查（未授权访问）与跨项目越权隔离验证。"""
    findings: list[ScanFindingCandidate] = []
    if check_access:
        for ep in options.get("protected_endpoints") or []:
            path = ep.get("path") if isinstance(ep, dict) else str(ep)
            method = (ep.get("method", "GET") if isinstance(ep, dict) else "GET").upper()
            url = urljoin(base_url, path)
            status_code, _, body = _controlled_call(
                db, project_id=project_id, guard=guard, method=method, url=url, headers={}, transcripts=transcripts
            )
            if status_code < 400:
                findings.append(
                    ScanFindingCandidate(
                        rule_id=f"access-unauth-{method}-{path}",
                        title=f"受保护接口允许未认证访问：{method} {path}",
                        risk_level="high",
                        cwe_id="CWE-306",
                        url=url,
                        evidence=f"未携带认证凭据调用返回 HTTP {status_code}，响应摘要：{redact_sensitive_text(body, 200)}",
                        remediation="在后端路由强制接入认证与角色权限校验，未认证请求统一返回 401/403",
                    )
                )

    if check_isolation:
        for ep in options.get("cross_project_endpoints") or []:
            path = ep.get("path") if isinstance(ep, dict) else str(ep)
            method = (ep.get("method", "GET") if isinstance(ep, dict) else "GET").upper()
            url = urljoin(base_url, path)
            status_code, _, body = _controlled_call(
                db,
                project_id=project_id,
                guard=guard,
                method=method,
                url=url,
                headers=auth_headers,
                transcripts=transcripts,
            )
            if status_code < 400:
                findings.append(
                    ScanFindingCandidate(
                        rule_id=f"idor-cross-project-{method}-{path}",
                        title=f"疑似跨项目越权访问（IDOR）：{method} {path}",
                        risk_level="critical",
                        cwe_id="CWE-639",
                        url=url,
                        evidence=f"使用当前项目凭据访问跨项目资源返回 HTTP {status_code}，响应摘要：{redact_sensitive_text(body, 200)}",
                        remediation="在服务层强制校验资源归属组织与项目 ID，跨项目越权统一返回 403 或 404",
                    )
                )
    return findings


def run_input_validation_and_leak_checks(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    auth_headers: dict[str, str],
    options: dict[str, Any],
    check_input: bool,
    check_leak: bool,
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    """输入校验异常响应检查与敏感信息泄露检查。"""
    findings: list[ScanFindingCandidate] = []
    inspect_paths = list(options.get("inspect_paths") or ["/"])

    if check_leak:
        for path in inspect_paths:
            url = urljoin(base_url, str(path))
            status_code, _, body = _controlled_call(
                db, project_id=project_id, guard=guard, method="GET", url=url, headers=auth_headers, transcripts=transcripts
            )
            for rule_id, pattern, title, risk, cwe in _LEAK_SIGNATURES:
                if pattern.search(body):
                    findings.append(
                        ScanFindingCandidate(
                            rule_id=f"{rule_id}-{path}",
                            title=title,
                            risk_level=risk,
                            cwe_id=cwe,
                            url=url,
                            evidence=f"HTTP {status_code} 响应体命中敏感特征（已脱敏）：{redact_sensitive_text(body, 240)}",
                            remediation="移除响应中的凭据、私钥或内部调试堆栈，生产环境关闭详细异常输出",
                        )
                    )

    if check_input:
        # 被动/非破坏性边界查询参数检查（只读 GET）；若需变异 POST/边界注入必须处于已审批 active 模式
        input_endpoints = options.get("input_probe_endpoints") or [
            {"method": "GET", "path": "/", "param": "q"},
        ]
        safe_probes = ["'", "\"<>", "../etc/passwd", "1' OR '1'='1"]
        for ep in input_endpoints:
            path = str(ep.get("path", "/"))
            method = str(ep.get("method", "GET")).upper()
            param_name = str(ep.get("param", "q"))
            is_mutating = method not in {"GET", "HEAD", "OPTIONS"}
            if is_mutating and not guard.allow_mutating_requests:
                continue
            url = urljoin(base_url, path)
            for payload in safe_probes:
                status_code, _, body = _controlled_call(
                    db,
                    project_id=project_id,
                    guard=guard,
                    method=method,
                    url=url,
                    headers=auth_headers,
                    params={param_name: payload} if method == "GET" else {},
                    body_type="json" if is_mutating else "none",
                    body_content={param_name: payload} if is_mutating else None,
                    is_mutating=is_mutating,
                    transcripts=transcripts,
                )
                if status_code >= 500 or _ERROR_EXPOSURE_RE.search(body):
                    findings.append(
                        ScanFindingCandidate(
                            rule_id=f"input-error-exposure-{method}-{path}",
                            title=f"边界输入触发未处理异常或错误信息泄露：{method} {path}",
                            risk_level="medium" if status_code >= 500 else "high",
                            cwe_id="CWE-209",
                            url=url,
                            evidence=f"输入参数 {param_name} 触发 HTTP {status_code}，摘要：{redact_sensitive_text(body, 240)}",
                            remediation="对输入参数执行严格 Schema 校验与参数化查询，统一捕获异常避免暴露内部错误",
                        )
                    )
                    break
    return findings
