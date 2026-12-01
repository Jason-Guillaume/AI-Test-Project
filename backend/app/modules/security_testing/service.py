"""授权业务安全测试业务编排服务。

核心能力与安全边界：
- 严格校验项目权限、授权目标（AuthorizedTarget）、非生产环境与主动扫描人工审批；
- 复用 Agent 04 的 send_controlled_http_request 与 Agent 02 的 ExecutionService（Job/TestRun/TestResult/Artifact）；
- 覆盖 HTTP 安全响应头、TLS、身份认证与会话、接口访问权限、越权及项目隔离、输入校验、敏感信息泄露、
  依赖安全（pip-audit）、源码安全（Bandit）、密钥泄露（Gitleaks）及本地 OWASP ZAP 集成；
- 安全发现自动指纹去重、敏感信息脱敏归档、缺陷草稿生成与人工确认后转正式缺陷。
"""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.schemas import DefectCreate, DefectOut
from app.modules.defects.defect_service import DefectService
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget, Credential, Environment
from app.modules.reports.models import Report
from app.modules.security_testing.code_checks import (
    inspect_local_code_engines,
    run_dependency_audit,
    run_secret_scan,
    run_source_code_audit,
)
from app.modules.security_testing.guardrails import (
    ScanExecutionGuard,
    ScanFindingCandidate,
    SecurityScanCancelledError,
    SecurityScanTimeoutError,
    SecurityScopeViolationError,
    cancel_security_run,
    list_active_security_run_ids,
    redact_sensitive_text,
    register_security_run,
    unregister_security_run,
    validate_active_scan_boundary,
)
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.security_testing.schemas import (
    ActiveScanApprovalRequest,
    SecurityDefectDraftOut,
    SecurityEnginesStatusOut,
    SecurityExecuteRequest,
    SecurityScanConfigUpdate,
)
from app.modules.security_testing.web_checks import (
    run_access_control_and_isolation_checks,
    run_auth_session_check,
    run_headers_check,
    run_input_validation_and_leak_checks,
    run_tls_check,
)
from app.modules.security_testing.zap_client import OwaspZapAdapter, validate_local_zap_url
from app.modules.system.service import record_audit

_RISK_PRIORITY_MAP = {"critical": "P0", "high": "P1", "medium": "P2", "low": "P3", "info": "P3"}
_RISK_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_DEFAULT_PASSIVE_CHECKS = ["headers", "tls", "auth_session", "sensitive_leak", "input_validation"]


def _resolve_credential_headers(db: Session, project_id: int, credential_id: int | None) -> dict[str, str]:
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


def _deduplicate_candidates(
    db: Session,
    project_id: int,
    candidates: list[ScanFindingCandidate],
) -> tuple[list[ScanFindingCandidate], int]:
    """对同批次候选发现及同项目已有未误报发现执行指纹去重。"""
    existing_keys: set[tuple[str, str, str]] = set()
    existing_rows = db.scalars(
        select(SecurityFinding).where(
            SecurityFinding.project_id == project_id,
            SecurityFinding.review_status != "false_positive",
        )
    ).all()
    for row in existing_rows:
        existing_keys.add((row.title.lower(), row.cwe_id.lower(), row.url.lower()))

    seen_fp: set[str] = set()
    unique: list[ScanFindingCandidate] = []
    dedup_count = 0
    for cand in candidates:
        fp = cand.fingerprint
        row_key = (cand.title.lower(), cand.cwe_id.lower(), cand.url.lower())
        if fp in seen_fp or row_key in existing_keys:
            dedup_count += 1
            continue
        seen_fp.add(fp)
        existing_keys.add(row_key)
        unique.append(cand)
    unique.sort(key=lambda item: _RISK_ORDER.get(item.risk_level, 9))
    return unique, dedup_count


class SecurityTestingService:
    """授权范围安全测试配置、审批、执行、去重归档、缺陷草稿与复核服务。"""

    @staticmethod
    def get_engines_status(db: Session, auth: AuthContext, project_id: int) -> SecurityEnginesStatusOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        engines = inspect_local_code_engines()
        engines["builtin_web_checks"] = {"installed": True, "path": "in-process"}
        engines["owasp_zap"] = {"installed": True, "path": "http-adapter (requires local ZAP daemon)"}
        return SecurityEnginesStatusOut(engines=engines, active_runs=list_active_security_run_ids())

    @staticmethod
    def list_configs(db: Session, auth: AuthContext, project_id: int) -> list[SecurityScanConfig]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(SecurityScanConfig)
                .where(SecurityScanConfig.project_id == project_id)
                .order_by(SecurityScanConfig.id.desc())
            ).all()
        )

    @staticmethod
    def create_config(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> SecurityScanConfig:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.scalar(
            select(AuthorizedTarget).where(
                AuthorizedTarget.id == data["target_id"], AuthorizedTarget.project_id == project_id
            )
        )
        if target is None:
            raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在，禁止配置未授权安全扫描")

        env_is_prod = False
        if data.get("environment_id"):
            env = db.scalar(
                select(Environment).where(
                    Environment.id == data["environment_id"], Environment.project_id == project_id
                )
            )
            if env is None:
                raise AppError(404, "ENVIRONMENT_NOT_FOUND", "关联环境不存在")
            env_is_prod = bool(env.is_production)

        validate_active_scan_boundary(
            scan_mode=str(data.get("scan_mode") or "passive"),
            target_allow_active=bool(target.allow_active_scan),
            env_is_production=env_is_prod,
            options=data.get("options") or {},
            require_approval=False,  # 创建时校验授权与非生产，执行前必须经过人工审批
        )
        if data.get("zap_api_url"):
            data["zap_api_url"] = validate_local_zap_url(str(data["zap_api_url"]))

        cfg = SecurityScanConfig(project_id=project_id, **data)
        db.add(cfg)
        db.flush()
        record_audit(
            db,
            action="security.config.create",
            resource_type="security_scan_config",
            resource_id=cfg.id,
            summary=f"创建安全扫描配置：{cfg.name}（{cfg.scan_mode}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def update_config(
        db: Session, auth: AuthContext, project_id: int, config_id: int, body: SecurityScanConfigUpdate
    ) -> SecurityScanConfig:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(
            select(SecurityScanConfig).where(
                SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
            )
        )
        if cfg is None:
            raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
        target = db.get(AuthorizedTarget, cfg.target_id)
        if target is None or target.project_id != project_id:
            raise AppError(403, "TARGET_NOT_AUTHORIZED", "目标未授权")

        updates = body.model_dump(exclude_unset=True)
        new_mode = str(updates.get("scan_mode", cfg.scan_mode))
        new_env_id = updates.get("environment_id", cfg.environment_id)
        env_is_prod = False
        if new_env_id:
            env = db.scalar(select(Environment).where(Environment.id == new_env_id, Environment.project_id == project_id))
            if env is None:
                raise AppError(404, "ENVIRONMENT_NOT_FOUND", "关联环境不存在")
            env_is_prod = bool(env.is_production)

        validate_active_scan_boundary(
            scan_mode=new_mode,
            target_allow_active=bool(target.allow_active_scan),
            env_is_production=env_is_prod,
            options=updates.get("options", cfg.options or {}),
            require_approval=False,
        )
        if updates.get("zap_api_url"):
            updates["zap_api_url"] = validate_local_zap_url(str(updates["zap_api_url"]))

        for k, v in updates.items():
            setattr(cfg, k, v)
        record_audit(
            db,
            action="security.config.update",
            resource_type="security_scan_config",
            resource_id=cfg.id,
            summary=f"更新安全扫描配置：{cfg.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def delete_config(db: Session, auth: AuthContext, project_id: int, config_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(
            select(SecurityScanConfig).where(
                SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
            )
        )
        if cfg is None:
            raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
        record_audit(
            db,
            action="security.config.delete",
            resource_type="security_scan_config",
            resource_id=cfg.id,
            summary=f"删除安全扫描配置：{cfg.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.delete(cfg)
        db.commit()

    @staticmethod
    def approve_active_scan(
        db: Session, auth: AuthContext, project_id: int, config_id: int, body: ActiveScanApprovalRequest
    ) -> SecurityScanConfig:
        """为主动安全测试配置登记人工审批记录（项目负责人权限）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(
            select(SecurityScanConfig).where(
                SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
            )
        )
        if cfg is None:
            raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
        target = db.get(AuthorizedTarget, cfg.target_id)
        if target is None or target.project_id != project_id:
            raise AppError(403, "TARGET_NOT_AUTHORIZED", "目标未授权")
        env_is_prod = False
        if cfg.environment_id:
            env = db.get(Environment, cfg.environment_id)
            env_is_prod = bool(env and env.is_production)

        validate_active_scan_boundary(
            scan_mode="active",
            target_allow_active=bool(target.allow_active_scan),
            env_is_production=env_is_prod,
            options=cfg.options or {},
            require_approval=False,
        )
        opts = dict(cfg.options or {})
        opts["active_scan_approval"] = {
            "approved": body.approved,
            "approved_by": auth.username,
            "approved_user_id": auth.user_id,
            "approved_at": datetime.now(UTC).isoformat(),
            "approval_note": body.approval_note,
        }
        cfg.options = opts
        record_audit(
            db,
            action="security.active_scan.approve",
            resource_type="security_scan_config",
            resource_id=cfg.id,
            summary=f"主动安全扫描审批（approved={body.approved}）：{cfg.name} - {body.approval_note}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def execute_scan(
        db: Session,
        auth: AuthContext,
        project_id: int,
        config_id: int,
        override: SecurityExecuteRequest | None = None,
    ) -> TestRunOut:
        """在完整安全边界下执行受控安全扫描，写入统一 Job/TestRun/TestResult/Artifact/Report。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(
            select(SecurityScanConfig).where(
                SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id
            )
        )
        if cfg is None:
            raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
        target = db.get(AuthorizedTarget, cfg.target_id)
        if target is None or target.project_id != project_id:
            raise AppError(403, "TARGET_NOT_AUTHORIZED", "目标未授权")

        env_is_prod = False
        if cfg.environment_id:
            env = db.get(Environment, cfg.environment_id)
            env_is_prod = bool(env and env.is_production)

        opts = dict(cfg.options or {})
        validate_active_scan_boundary(
            scan_mode=cfg.scan_mode,
            target_allow_active=bool(target.allow_active_scan),
            env_is_production=env_is_prod,
            options=opts,
            require_approval=True,
        )

        target_url = f"{target.scheme}://{target.host}:{target.port}/"
        timeout_seconds = int((override.timeout_seconds if override and override.timeout_seconds else opts.get("timeout_seconds")) or 120)
        rate_limit_rps = float((override.rate_limit_rps if override and override.rate_limit_rps else opts.get("rate_limit_rps")) or 5.0)
        max_requests = int((override.max_requests if override and override.max_requests else opts.get("max_requests")) or 50)
        allowed_prefixes = list(opts.get("allowed_path_prefixes") or ["/"])

        requested_checks = list(
            (override.check_types if override and override.check_types else opts.get("check_types"))
            or _DEFAULT_PASSIVE_CHECKS
        )
        if cfg.zap_api_url and "zap" not in requested_checks:
            requested_checks.append("zap")

        auth_headers = _resolve_credential_headers(db, project_id, cfg.auth_credential_id)

        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="security",
            user_id=auth.user_id,
            payload={
                "config_id": cfg.id,
                "target": target_url,
                "scan_mode": cfg.scan_mode,
                "check_types": requested_checks,
            },
            timeout_seconds=timeout_seconds,
        )
        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="security",
            name=f"安全扫描：{cfg.name}",
            user_id=auth.user_id,
            job_id=job.id,
            environment_id=cfg.environment_id,
        )
        db.commit()

        cancel_event = register_security_run(run.id)
        guard = ScanExecutionGuard(
            run_id=run.id,
            allowed_scheme=target.scheme.lower(),
            allowed_host=target.host.lower(),
            allowed_port=int(target.port),
            allowed_path_prefixes=allowed_prefixes,
            rate_limit_rps=rate_limit_rps,
            max_requests=max_requests,
            timeout_seconds=timeout_seconds,
            allow_mutating_requests=(cfg.scan_mode == "active" and not env_is_prod),
            cancel_event=cancel_event,
        )

        all_candidates: list[ScanFindingCandidate] = []
        transcripts: list[dict[str, Any]] = []
        engines_used: dict[str, str] = {}
        scan_outcome = "succeeded"
        scan_error = ""
        start_ts = time.perf_counter()

        try:
            if "headers" in requested_checks:
                t0 = time.perf_counter()
                cands = run_headers_check(
                    db, project_id=project_id, base_url=target_url, guard=guard, auth_headers=auth_headers, transcripts=transcripts
                )
                all_candidates.extend(cands)
                engines_used["headers"] = "builtin_http_guard"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="HTTP 安全响应头检查",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项响应头风险",
                    metrics_json={"findings": len(cands)},
                )

            if "tls" in requested_checks:
                t0 = time.perf_counter()
                cands = run_tls_check(
                    scheme=target.scheme, host=target.host, port=int(target.port), base_url=target_url, guard=guard
                )
                all_candidates.extend(cands)
                engines_used["tls"] = "python_ssl"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="TLS 传输安全检查",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项 TLS 配置风险",
                    metrics_json={"findings": len(cands)},
                )

            if "auth_session" in requested_checks:
                t0 = time.perf_counter()
                cands = run_auth_session_check(
                    db, project_id=project_id, base_url=target_url, guard=guard, options=opts, transcripts=transcripts
                )
                all_candidates.extend(cands)
                engines_used["auth_session"] = "builtin_http_guard"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="身份认证与会话安全检查",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项会话安全风险",
                    metrics_json={"findings": len(cands)},
                )

            if "access_control" in requested_checks or "isolation" in requested_checks:
                t0 = time.perf_counter()
                cands = run_access_control_and_isolation_checks(
                    db,
                    project_id=project_id,
                    base_url=target_url,
                    guard=guard,
                    auth_headers=auth_headers,
                    options=opts,
                    check_access="access_control" in requested_checks,
                    check_isolation="isolation" in requested_checks,
                    transcripts=transcripts,
                )
                all_candidates.extend(cands)
                engines_used["access_control"] = "builtin_http_guard"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="接口访问权限与越权隔离检查",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项权限/越权风险",
                    metrics_json={"findings": len(cands)},
                )

            if "input_validation" in requested_checks or "sensitive_leak" in requested_checks:
                t0 = time.perf_counter()
                cands = run_input_validation_and_leak_checks(
                    db,
                    project_id=project_id,
                    base_url=target_url,
                    guard=guard,
                    auth_headers=auth_headers,
                    options=opts,
                    check_input="input_validation" in requested_checks,
                    check_leak="sensitive_leak" in requested_checks,
                    transcripts=transcripts,
                )
                all_candidates.extend(cands)
                engines_used["input_and_leak"] = "builtin_http_guard"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="输入校验与敏感信息泄露检查",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项输入/泄露风险",
                    metrics_json={"findings": len(cands)},
                )

            if "dependency_audit" in requested_checks and opts.get("requirements_path"):
                t0 = time.perf_counter()
                cands, eng = run_dependency_audit(requirements_path=str(opts["requirements_path"]), guard=guard)
                all_candidates.extend(cands)
                engines_used["dependency_audit"] = eng
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title=f"依赖组件安全检查 ({eng})",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项依赖风险",
                    metrics_json={"findings": len(cands), "engine": eng},
                )

            if "source_code_audit" in requested_checks and opts.get("source_path"):
                t0 = time.perf_counter()
                cands, eng = run_source_code_audit(source_path=str(opts["source_path"]), guard=guard)
                all_candidates.extend(cands)
                engines_used["source_code_audit"] = eng
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title=f"源码安全检查 ({eng})",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项源码风险",
                    metrics_json={"findings": len(cands), "engine": eng},
                )

            if "secret_scan" in requested_checks and opts.get("source_path"):
                t0 = time.perf_counter()
                cands, eng = run_secret_scan(source_path=str(opts["source_path"]), guard=guard)
                all_candidates.extend(cands)
                engines_used["secret_scan"] = eng
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title=f"敏感密钥泄露检查 ({eng})",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"发现 {len(cands)} 项密钥泄露风险",
                    metrics_json={"findings": len(cands), "engine": eng},
                )

            if "zap" in requested_checks and cfg.zap_api_url:
                t0 = time.perf_counter()
                zap_api_key = ""
                if opts.get("zap_api_key_credential_id"):
                    cred = db.scalar(
                        select(Credential).where(
                            Credential.id == int(opts["zap_api_key_credential_id"]),
                            Credential.project_id == project_id,
                        )
                    )
                    if cred:
                        zap_api_key = decrypt_secret(cred.encrypted_value).strip()
                adapter = OwaspZapAdapter(cfg.zap_api_url, api_key=zap_api_key)
                cands = adapter.run_controlled_scan(
                    target_url=target_url,
                    scan_mode=cfg.scan_mode,
                    guard=guard,
                    max_spider_children=int(opts.get("zap_max_children", 10)),
                )
                all_candidates.extend(cands)
                engines_used["zap"] = "owasp-zap"
                ExecutionService.add_result(
                    db,
                    run=run,
                    case_title="OWASP ZAP 授权扫描",
                    status="passed" if not cands else "failed",
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    actual_result=f"ZAP 报告 {len(cands)} 项告警",
                    metrics_json={"findings": len(cands), "engine": "owasp-zap"},
                )
        except SecurityScanCancelledError as exc:
            scan_outcome = "cancelled"
            scan_error = str(exc)
            ExecutionService.add_result(db, run=run, case_title="安全扫描中止", status="blocked", error_message=scan_error)
        except (SecurityScanTimeoutError, SecurityScopeViolationError) as exc:
            scan_outcome = "timeout" if isinstance(exc, SecurityScanTimeoutError) else "failed"
            scan_error = str(exc)
            ExecutionService.add_result(db, run=run, case_title="安全边界拦截/超时", status="error", error_message=scan_error)
        except Exception as exc:  # noqa: BLE001
            scan_outcome = "failed"
            scan_error = redact_sensitive_text(str(exc), 400)
            ExecutionService.add_result(db, run=run, case_title="安全扫描异常", status="error", error_message=scan_error)
        finally:
            unregister_security_run(run.id)

        unique_candidates, dedup_count = _deduplicate_candidates(db, project_id, all_candidates)
        persisted_findings: list[SecurityFinding] = []
        for cand in unique_candidates:
            row = SecurityFinding(
                project_id=project_id,
                run_id=run.id,
                scan_config_id=cfg.id,
                title=cand.title[:255],
                risk_level=cand.risk_level,
                cwe_id=cand.cwe_id[:32],
                url=cand.url[:1000],
                evidence=redact_sensitive_text(cand.evidence, 1200),
                remediation=redact_sensitive_text(cand.remediation, 1200),
            )
            db.add(row)
            persisted_findings.append(row)
        db.flush()

        artifact_ids: list[int] = []
        if transcripts:
            art_t = ExecutionService.save_artifact(
                db,
                project_id=project_id,
                run_id=run.id,
                kind="log",
                filename="security_http_transcripts.json",
                content=json.dumps(transcripts, ensure_ascii=False, indent=2).encode("utf-8"),
                content_type="application/json",
            )
            artifact_ids.append(art_t.id)

        evidence_bundle = {
            "target": target_url,
            "scan_mode": cfg.scan_mode,
            "engines_used": engines_used,
            "requests_sent": guard.request_count,
            "deduplicated_count": dedup_count,
            "findings": [
                {
                    "id": f.id,
                    "title": f.title,
                    "risk_level": f.risk_level,
                    "cwe_id": f.cwe_id,
                    "url": f.url,
                    "evidence": f.evidence,
                }
                for f in persisted_findings
            ],
        }
        art_e = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            kind="report",
            filename="security_findings_evidence.json",
            content=json.dumps(evidence_bundle, ensure_ascii=False, indent=2).encode("utf-8"),
            content_type="application/json",
        )
        artifact_ids.append(art_e.id)

        risk_breakdown = {lvl: sum(1 for f in persisted_findings if f.risk_level == lvl) for lvl in _RISK_ORDER}
        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "target": target_url,
                "scan_mode": cfg.scan_mode,
                "findings_count": len(persisted_findings),
                "deduplicated_count": dedup_count,
                "risk_breakdown": risk_breakdown,
                "engines_used": engines_used,
                "requests_sent": guard.request_count,
                "artifact_ids": artifact_ids,
                "elapsed_ms": int((time.perf_counter() - start_ts) * 1000),
            },
        )
        if scan_outcome == "cancelled":
            run.status = "cancelled"
        ExecutionService.finish_job(db, job, status=scan_outcome, error_message=scan_error)
        db.add(
            Report(
                project_id=project_id,
                run_id=run.id,
                report_type="security",
                title=f"安全报告：{cfg.name}",
                summary_json=run.summary_json,
                created_by=auth.user_id,
            )
        )
        record_audit(
            db,
            action="security.scan.execute",
            resource_type="test_run",
            resource_id=run.id,
            summary=f"执行安全扫描 {cfg.name}（{cfg.scan_mode}），状态={scan_outcome}，新增发现={len(persisted_findings)}，去重={dedup_count}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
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

    @staticmethod
    def list_findings(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        risk_level: str | None = None,
        review_status: str | None = None,
        run_id: int | None = None,
    ) -> list[SecurityFinding]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SecurityFinding).where(SecurityFinding.project_id == project_id)
        if risk_level:
            stmt = stmt.where(SecurityFinding.risk_level == risk_level)
        if review_status:
            stmt = stmt.where(SecurityFinding.review_status == review_status)
        if run_id is not None:
            stmt = stmt.where(SecurityFinding.run_id == run_id)
        return list(db.scalars(stmt.order_by(SecurityFinding.id.desc())).all())

    @staticmethod
    def build_defect_draft(db: Session, auth: AuthContext, project_id: int, finding_id: int) -> SecurityDefectDraftOut:
        """从安全发现生成待人工确认的缺陷草稿（不直接写入 defects 表）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        finding = db.scalar(
            select(SecurityFinding).where(SecurityFinding.id == finding_id, SecurityFinding.project_id == project_id)
        )
        if finding is None:
            raise AppError(404, "FINDING_NOT_FOUND", "安全发现不存在")
        sev = finding.risk_level if finding.risk_level in {"critical", "high", "medium", "low"} else "medium"
        return SecurityDefectDraftOut(
            finding_id=finding.id,
            project_id=project_id,
            run_id=finding.run_id,
            title=f"[安全] {finding.title}"[:255],
            category="security",
            severity=sev,
            priority=_RISK_PRIORITY_MAP.get(finding.risk_level, "P2"),
            reproduction_steps=f"目标：{finding.url}\nCWE：{finding.cwe_id or 'N/A'}\n扫描批次：#{finding.run_id}",
            actual_result=redact_sensitive_text(finding.evidence, 1000),
            expected_result=redact_sensitive_text(finding.remediation, 1000),
            requires_human_confirmation=True,
        )

    @staticmethod
    def review_and_convert_to_defect(
        db: Session,
        auth: AuthContext,
        project_id: int,
        finding_id: int,
        *,
        review_status: str,
        convert_to_defect: bool = False,
        defect_title: str | None = None,
        defect_severity: str | None = None,
        assignee_user_id: int | None = None,
    ) -> tuple[SecurityFinding, DefectOut | None]:
        """人工复核安全发现；确认后按权限与人工确认规则创建正式缺陷。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        finding = db.scalar(
            select(SecurityFinding).where(SecurityFinding.id == finding_id, SecurityFinding.project_id == project_id)
        )
        if finding is None:
            raise AppError(404, "FINDING_NOT_FOUND", "安全发现不存在")
        finding.review_status = review_status
        defect_out: DefectOut | None = None

        if convert_to_defect:
            if review_status != "confirmed":
                raise AppError(400, "MUST_CONFIRM_BEFORE_CONVERT", "必须先人工复核确认为 confirmed 后才能转为正式缺陷")
            if finding.defect_id is not None:
                raise AppError(409, "FINDING_ALREADY_CONVERTED", f"该安全发现已关联缺陷 #{finding.defect_id}，请勿重复创建")
            sev = defect_severity or (
                finding.risk_level if finding.risk_level in {"critical", "high", "medium", "low"} else "medium"
            )
            defect_out = DefectService.create_defect(
                db,
                auth,
                project_id,
                DefectCreate(
                    title=(defect_title or f"[安全] {finding.title}")[:255],
                    category="security",
                    severity=sev,  # type: ignore[arg-type]
                    priority=_RISK_PRIORITY_MAP.get(sev, "P2"),  # type: ignore[arg-type]
                    reproduction_steps=f"目标：{finding.url}\nCWE：{finding.cwe_id or 'N/A'}\n扫描批次：#{finding.run_id}",
                    actual_result=redact_sensitive_text(finding.evidence, 1000),
                    expected_result=redact_sensitive_text(finding.remediation, 1000),
                    assignee_user_id=assignee_user_id,
                    linked_run_id=finding.run_id,
                ),
            )
            finding.defect_id = defect_out.id
            finding.review_status = "converted"

        record_audit(
            db,
            action="security.finding.review",
            resource_type="security_finding",
            resource_id=finding.id,
            summary=f"复核安全发现 #{finding.id} -> {finding.review_status}"
            + (f"（转缺陷 #{finding.defect_id}）" if finding.defect_id else ""),
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(finding)
        return finding, defect_out
