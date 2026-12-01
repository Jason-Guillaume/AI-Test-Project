"""被动 Web 安全检查器：受控 HTTP 调用、安全响应头、TLS 证书与会话 Cookie 检查。"""
from __future__ import annotations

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


def controlled_http_call(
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
    """统一经过 ScanExecutionGuard 管控的受控 HTTP 请求，并记录脱敏转录。"""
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
    status_code, resp_headers, _ = controlled_http_call(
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


def _inspect_tls_handshake(host: str, port: int, base_url: str) -> list[ScanFindingCandidate]:
    """执行真实 TLS 握手并校验协商协议版本与证书有效期。"""
    findings: list[ScanFindingCandidate] = []
    ctx = ssl.create_default_context()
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
    if scheme.lower() != "https":
        return [
            ScanFindingCandidate(
                rule_id="tls-plaintext-http",
                title="目标站点使用明文 HTTP 而非 HTTPS 传输",
                risk_level="medium",
                cwe_id="CWE-319",
                url=base_url,
                evidence=f"目标协议为 {scheme}://{host}:{port}，传输层未启用 TLS 加密",
                remediation="建议在测试/生产前置网关启用 TLS 1.2+ 并强制跳转 HTTPS",
            )
        ]
    try:
        return _inspect_tls_handshake(host, port, base_url)
    except ssl.SSLCertVerificationError as exc:
        return [
            ScanFindingCandidate(
                rule_id="tls-cert-invalid",
                title="TLS 证书校验失败（自签名或域名不匹配）",
                risk_level="high",
                cwe_id="CWE-295",
                url=base_url,
                evidence=redact_sensitive_text(str(exc), 300),
                remediation="部署有效且域名匹配的受信任证书",
            )
        ]
    except OSError as exc:
        return [
            ScanFindingCandidate(
                rule_id="tls-handshake-error",
                title="TLS 握手检测失败",
                risk_level="info",
                cwe_id="CWE-295",
                url=base_url,
                evidence=redact_sensitive_text(str(exc), 300),
                remediation="检查目标端口 TLS 服务可达性与配置",
            )
        ]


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
    status_code, resp_headers, _ = controlled_http_call(
        db, project_id=project_id, guard=guard, method="GET", url=url, transcripts=transcripts
    )
    set_cookie = next((v for k, v in resp_headers.items() if k.lower() == "set-cookie"), "")
    if not set_cookie:
        return findings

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
