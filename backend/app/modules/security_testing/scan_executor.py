"""授权业务安全扫描任务执行编排与取消控制。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget, Credential
from app.modules.security_testing.code_checks import (
    run_dependency_audit,
    run_secret_scan,
    run_source_code_audit,
)
from app.modules.security_testing.config_service import load_config_and_target
from app.modules.security_testing.finding_service import finalize_scan_findings_and_report
from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    SecurityScanCancelledError,
    SecurityScanTimeoutError,
    SecurityScopeViolationError,
    cancel_security_run,
    redact_sensitive_text,
    register_security_run,
    unregister_security_run,
    validate_active_scan_boundary,
)
from app.modules.security_testing.models import SecurityScanConfig
from app.modules.security_testing.schemas import SecurityExecuteRequest
from app.modules.security_testing.web_checks import (
    run_access_control_and_isolation_checks,
    run_auth_session_check,
    run_headers_check,
    run_input_validation_and_leak_checks,
    run_tls_check,
)
from app.modules.security_testing.zap_client import OwaspZapAdapter
from app.modules.system.service import record_audit

_DEFAULT_PASSIVE_CHECKS = ["headers", "tls", "auth_session", "sensitive_leak", "input_validation"]


@dataclass
class _ScanContext:
    db: Session
    project_id: int
    cfg: SecurityScanConfig
    target: AuthorizedTarget
    run: TestRun
    target_url: str
    opts: dict[str, Any]
    requested_checks: set[str]
    auth_headers: dict[str, str]
    guard: ScanExecutionGuard
    all_candidates: list[ScanFindingCandidate] = field(default_factory=list)
    transcripts: list[dict[str, Any]] = field(default_factory=list)
    engines_used: dict[str, str] = field(default_factory=dict)


def resolve_credential_headers(db: Session, project_id: int, credential_id: int | None) -> dict[str, str]:
    """从加密凭据表解析认证头，明文仅留在内存请求中，绝不落库或写入日志。"""
    if not credential_id:
        return {}
    cred = db.scalar(select(Credential).where(Credential.id == credential_id, Credential.project_id == project_id))
    if cred is None:
        raise AppError(404, "CREDENTIAL_NOT_FOUND", "关联认证凭据不存在")
    raw = decrypt_secret(cred.encrypted_value).strip()
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items()}
        except ValueError:
            pass
    if cred.kind == "bearer_token" or raw.lower().startswith("bearer "):
        return {"Authorization": raw if raw.lower().startswith("bearer ") else f"Bearer {raw}"}
    if cred.kind == "cookie":
        return {"Cookie": raw}
    return {"Authorization": f"Bearer {raw}"}


def _record_check_result(
    ctx: _ScanContext,
    *,
    engine_key: str,
    engine_name: str,
    case_title: str,
    actual_tpl: str,
    candidates: list[ScanFindingCandidate],
    started_at: float,
    include_engine_metric: bool = False,
) -> None:
    ctx.all_candidates.extend(candidates)
    ctx.engines_used[engine_key] = engine_name
    metrics: dict[str, Any] = {"findings": len(candidates), "check_id": engine_key}
    if include_engine_metric:
        metrics["engine"] = engine_name
    envelope = build_evidence_envelope(
        project_id=ctx.project_id,
        run_id=ctx.run.id,
        asset_type="security_scan",
        asset_id=ctx.cfg.id,
        asset_revision=ctx.cfg.scan_mode,
        coverage_role="partial",  # 扫描完成或 0 发现本身不等于业务用例全量通过
        environment_id=ctx.run.environment_id,
        test_identity=f"security_scan:{ctx.cfg.id}:{engine_key}",
        provenance="security_scan",
        evidence_scope="security_scan_check",
        extra={"check_id": engine_key, "engine": engine_name, "findings_count": len(candidates)},
    )
    ExecutionService.add_result(
        ctx.db,
        run=ctx.run,
        case_title=case_title,
        status="passed" if not candidates else "failed",
        duration_ms=int((time.perf_counter() - started_at) * 1000),
        actual_result=actual_tpl.format(count=len(candidates)),
        metrics_json=attach_evidence_envelope(metrics, envelope),
    )


def _run_web_security_checks(ctx: _ScanContext) -> None:
    checks = ctx.requested_checks
    if "headers" in checks:
        t0 = time.perf_counter()
        cands = run_headers_check(
            ctx.db, project_id=ctx.project_id, base_url=ctx.target_url,
            guard=ctx.guard, auth_headers=ctx.auth_headers, transcripts=ctx.transcripts,
        )
        _record_check_result(ctx, engine_key="headers", engine_name="builtin_http_guard", case_title="HTTP 安全响应头检查", actual_tpl="发现 {count} 项响应头风险", candidates=cands, started_at=t0)

    if "tls" in checks:
        t0 = time.perf_counter()
        cands = run_tls_check(
            scheme=ctx.target.scheme, host=ctx.target.host, port=int(ctx.target.port), base_url=ctx.target_url, guard=ctx.guard
        )
        _record_check_result(ctx, engine_key="tls", engine_name="python_ssl", case_title="TLS 传输安全检查", actual_tpl="发现 {count} 项 TLS 配置风险", candidates=cands, started_at=t0)

    if "auth_session" in checks:
        t0 = time.perf_counter()
        cands = run_auth_session_check(
            ctx.db, project_id=ctx.project_id, base_url=ctx.target_url, guard=ctx.guard, options=ctx.opts, transcripts=ctx.transcripts
        )
        _record_check_result(ctx, engine_key="auth_session", engine_name="builtin_http_guard", case_title="身份认证与会话安全检查", actual_tpl="发现 {count} 项会话安全风险", candidates=cands, started_at=t0)

    if "access_control" in checks or "isolation" in checks:
        t0 = time.perf_counter()
        cands = run_access_control_and_isolation_checks(
            ctx.db, project_id=ctx.project_id, base_url=ctx.target_url, guard=ctx.guard, auth_headers=ctx.auth_headers,
            options=ctx.opts, check_access="access_control" in checks, check_isolation="isolation" in checks, transcripts=ctx.transcripts,
        )
        _record_check_result(ctx, engine_key="access_control", engine_name="builtin_http_guard", case_title="接口访问权限与越权隔离检查", actual_tpl="发现 {count} 项权限/越权风险", candidates=cands, started_at=t0)

    if "input_validation" in checks or "sensitive_leak" in checks:
        t0 = time.perf_counter()
        cands = run_input_validation_and_leak_checks(
            ctx.db, project_id=ctx.project_id, base_url=ctx.target_url, guard=ctx.guard, auth_headers=ctx.auth_headers,
            options=ctx.opts, check_input="input_validation" in checks, check_leak="sensitive_leak" in checks, transcripts=ctx.transcripts,
        )
        _record_check_result(ctx, engine_key="input_and_leak", engine_name="builtin_http_guard", case_title="输入校验与敏感信息泄露检查", actual_tpl="发现 {count} 项输入/泄露风险", candidates=cands, started_at=t0)


def _run_code_and_zap_checks(ctx: _ScanContext) -> None:
    checks = ctx.requested_checks
    if "dependency_audit" in checks and ctx.opts.get("requirements_path"):
        t0 = time.perf_counter()
        cands, eng = run_dependency_audit(requirements_path=str(ctx.opts["requirements_path"]), guard=ctx.guard)
        _record_check_result(ctx, engine_key="dependency_audit", engine_name=eng, case_title=f"依赖组件安全检查 ({eng})", actual_tpl="发现 {count} 项依赖风险", candidates=cands, started_at=t0, include_engine_metric=True)

    if "source_code_audit" in checks and ctx.opts.get("source_path"):
        t0 = time.perf_counter()
        cands, eng = run_source_code_audit(source_path=str(ctx.opts["source_path"]), guard=ctx.guard)
        _record_check_result(ctx, engine_key="source_code_audit", engine_name=eng, case_title=f"源码安全检查 ({eng})", actual_tpl="发现 {count} 项源码风险", candidates=cands, started_at=t0, include_engine_metric=True)

    if "secret_scan" in checks and ctx.opts.get("source_path"):
        t0 = time.perf_counter()
        cands, eng = run_secret_scan(source_path=str(ctx.opts["source_path"]), guard=ctx.guard)
        _record_check_result(ctx, engine_key="secret_scan", engine_name=eng, case_title=f"敏感密钥泄露检查 ({eng})", actual_tpl="发现 {count} 项密钥泄露风险", candidates=cands, started_at=t0, include_engine_metric=True)

    if "zap" in checks and ctx.cfg.zap_api_url:
        t0 = time.perf_counter()
        zap_api_key = ""
        if ctx.opts.get("zap_api_key_credential_id"):
            cred = ctx.db.scalar(
                select(Credential).where(
                    Credential.id == int(ctx.opts["zap_api_key_credential_id"]),
                    Credential.project_id == ctx.project_id,
                )
            )
            if cred:
                zap_api_key = decrypt_secret(cred.encrypted_value).strip()
        adapter = OwaspZapAdapter(ctx.cfg.zap_api_url, api_key=zap_api_key)
        cands = adapter.run_controlled_scan(
            target_url=ctx.target_url,
            scan_mode=ctx.cfg.scan_mode,
            guard=ctx.guard,
            max_spider_children=int(ctx.opts.get("zap_max_children", 10)),
        )
        _record_check_result(ctx, engine_key="zap", engine_name="owasp-zap", case_title="OWASP ZAP 授权扫描", actual_tpl="ZAP 报告 {count} 项告警", candidates=cands, started_at=t0, include_engine_metric=True)


def _run_all_checks_safely(ctx: _ScanContext) -> tuple[str, str]:
    try:
        _run_web_security_checks(ctx)
        _run_code_and_zap_checks(ctx)
        return "succeeded", ""
    except SecurityScanCancelledError as exc:
        ExecutionService.add_result(ctx.db, run=ctx.run, case_title="安全扫描中止", status="blocked", error_message=str(exc))
        return "cancelled", str(exc)
    except (SecurityScanTimeoutError, SecurityScopeViolationError) as exc:
        outcome = "timeout" if isinstance(exc, SecurityScanTimeoutError) else "failed"
        ExecutionService.add_result(ctx.db, run=ctx.run, case_title="安全边界拦截/超时", status="error", error_message=str(exc))
        return outcome, str(exc)
    except Exception as exc:  # noqa: BLE001
        err_text = redact_sensitive_text(str(exc), 400)
        ExecutionService.add_result(ctx.db, run=ctx.run, case_title="安全扫描异常", status="error", error_message=err_text)
        return "failed", err_text
    finally:
        unregister_security_run(ctx.run.id)


def execute_scan(
    db: Session,
    auth: AuthContext,
    project_id: int,
    config_id: int,
    override: SecurityExecuteRequest | None = None,
) -> TestRunOut:
    """在完整安全边界下执行受控安全扫描，写入统一 Job/TestRun/TestResult/Artifact/Report。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    cfg, target, env_is_prod = load_config_and_target(db, project_id, config_id)
    opts = dict(cfg.options or {})
    validate_active_scan_boundary(
        scan_mode=cfg.scan_mode, target_allow_active=bool(target.allow_active_scan),
        env_is_production=env_is_prod, options=opts, require_approval=True,
    )

    target_url = f"{target.scheme}://{target.host}:{target.port}/"
    timeout_seconds = int((override.timeout_seconds if override and override.timeout_seconds else opts.get("timeout_seconds")) or 120)
    rate_limit_rps = float((override.rate_limit_rps if override and override.rate_limit_rps else opts.get("rate_limit_rps")) or 5.0)
    max_requests = int((override.max_requests if override and override.max_requests else opts.get("max_requests")) or 50)
    requested_checks = list((override.check_types if override and override.check_types else opts.get("check_types")) or _DEFAULT_PASSIVE_CHECKS)
    if cfg.zap_api_url and "zap" not in requested_checks:
        requested_checks.append("zap")

    auth_headers = resolve_credential_headers(db, project_id, cfg.auth_credential_id)
    job = ExecutionService.create_job(
        db, org_id=org_id, project_id=project_id, job_type="security", user_id=auth.user_id,
        payload={"config_id": cfg.id, "target": target_url, "scan_mode": cfg.scan_mode, "check_types": requested_checks},
        timeout_seconds=timeout_seconds,
    )
    run = ExecutionService.create_run(
        db, org_id=org_id, project_id=project_id, run_type="security",
        name=f"安全扫描：{cfg.name}", user_id=auth.user_id, job_id=job.id, environment_id=cfg.environment_id,
    )
    db.commit()

    guard = ScanExecutionGuard(
        run_id=run.id, allowed_scheme=target.scheme.lower(), allowed_host=target.host.lower(),
        allowed_port=int(target.port), allowed_path_prefixes=list(opts.get("allowed_path_prefixes") or ["/"]),
        rate_limit_rps=rate_limit_rps, max_requests=max_requests, timeout_seconds=timeout_seconds,
        allow_mutating_requests=(cfg.scan_mode == "active" and not env_is_prod),
        cancel_event=register_security_run(run.id),
    )
    ctx = _ScanContext(
        db=db, project_id=project_id, cfg=cfg, target=target, run=run, target_url=target_url,
        opts=opts, requested_checks=set(requested_checks), auth_headers=auth_headers, guard=guard,
    )
    start_ts = time.perf_counter()
    scan_outcome, scan_error = _run_all_checks_safely(ctx)
    return finalize_scan_findings_and_report(
        db, auth, org_id=org_id, project_id=project_id, cfg=cfg, job=job, run=run, target_url=target_url,
        all_candidates=ctx.all_candidates, transcripts=ctx.transcripts, engines_used=ctx.engines_used,
        requests_sent=guard.request_count, scan_outcome=scan_outcome, scan_error=scan_error,
        elapsed_ms=int((time.perf_counter() - start_ts) * 1000),
    )


def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
    """向运行中的安全扫描任务发送真实取消信号并记录审计。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    run = db.scalar(
        select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == "security")
    )
    if run is None:
        raise AppError(404, "RUN_NOT_FOUND", "安全扫描执行记录不存在")
    signalled = cancel_security_run(run_id)
    if run.job_id:
        job = db.get(Job, run.job_id)
        if job and job.status in {"queued", "running"}:
            job.status = "cancelled"
    record_audit(
        db,
        action="security.scan.cancel",
        resource_type="test_run",
        resource_id=run_id,
        summary=f"请求取消安全扫描 #{run_id}（signalled={signalled}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return {"run_id": run_id, "cancel_signalled": signalled, "status": "cancelling" if signalled else run.status}
