"""主动与业务边界 Web 安全检查器：访问权限、跨项目隔离、输入校验与敏感泄露检查。"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

from sqlalchemy.orm import Session

from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    redact_sensitive_text,
)
from app.modules.security_testing.passive_web_checks import controlled_http_call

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
            status_code, _, body = controlled_http_call(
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
            status_code, _, body = controlled_http_call(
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


def _check_sensitive_leaks(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    auth_headers: dict[str, str],
    inspect_paths: list[Any],
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    findings: list[ScanFindingCandidate] = []
    for path in inspect_paths:
        url = urljoin(base_url, str(path))
        status_code, _, body = controlled_http_call(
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
    return findings


def _check_input_probes(
    db: Session,
    *,
    project_id: int,
    base_url: str,
    guard: ScanExecutionGuard,
    auth_headers: dict[str, str],
    options: dict[str, Any],
    transcripts: list[dict[str, Any]],
) -> list[ScanFindingCandidate]:
    findings: list[ScanFindingCandidate] = []
    input_endpoints = options.get("input_probe_endpoints") or [{"method": "GET", "path": "/", "param": "q"}]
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
            status_code, _, body = controlled_http_call(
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
    if check_leak:
        inspect_paths = list(options.get("inspect_paths") or ["/"])
        findings.extend(
            _check_sensitive_leaks(
                db,
                project_id=project_id,
                base_url=base_url,
                guard=guard,
                auth_headers=auth_headers,
                inspect_paths=inspect_paths,
                transcripts=transcripts,
            )
        )
    if check_input:
        findings.extend(
            _check_input_probes(
                db,
                project_id=project_id,
                base_url=base_url,
                guard=guard,
                auth_headers=auth_headers,
                options=options,
                transcripts=transcripts,
            )
        )
    return findings
