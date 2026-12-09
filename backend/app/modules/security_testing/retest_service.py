"""历史安全扫描与单条安全发现的快捷重测（Retest）服务。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.security_testing.finding_service import finding_key_hash
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.security_testing.scan_executor import execute_scan
from app.modules.security_testing.schemas import (
    SecurityCheckType,
    SecurityExecuteRequest,
    SecurityFindingRetestOut,
)
from app.modules.system.service import record_audit

_CWE_CHECK_MAP: dict[str, list[SecurityCheckType]] = {
    "CWE-693": ["headers"],
    "CWE-1021": ["headers"],
    "CWE-319": ["tls", "headers"],
    "CWE-295": ["tls"],
    "CWE-327": ["tls"],
    "CWE-1004": ["auth_session"],
    "CWE-352": ["auth_session"],
    "CWE-614": ["auth_session"],
    "CWE-306": ["access_control"],
    "CWE-639": ["isolation"],
    "CWE-209": ["input_validation", "sensitive_leak"],
    "CWE-200": ["sensitive_leak", "headers"],
    "CWE-1104": ["dependency_audit"],
    "CWE-494": ["dependency_audit"],
    "CWE-95": ["source_code_audit"],
    "CWE-78": ["source_code_audit"],
    "CWE-502": ["source_code_audit"],
    "CWE-798": ["secret_scan"],
}


def _resolve_run_config_and_checks(db: Session, project_id: int, run: TestRun) -> tuple[int, list[str]]:
    job = db.get(Job, run.job_id) if run.job_id else None
    payload = (job.payload or {}) if job else {}
    config_id = payload.get("config_id")
    if not config_id:
        config_id = db.scalar(
            select(SecurityFinding.scan_config_id)
            .where(SecurityFinding.run_id == run.id, SecurityFinding.scan_config_id.is_not(None))
            .limit(1)
        )
    if not config_id:
        raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "历史扫描未关联有效安全扫描配置，无法重测")
    check_types = list(payload.get("check_types") or [])
    return int(config_id), check_types


def _infer_finding_checks(cfg: SecurityScanConfig, finding: SecurityFinding) -> list[SecurityCheckType]:
    mapped = _CWE_CHECK_MAP.get(finding.cwe_id.upper())
    if mapped:
        return list(mapped)
    cfg_checks = list((cfg.options or {}).get("check_types") or [])
    if cfg_checks:
        return cfg_checks  # type: ignore[return-value]
    return ["headers", "tls", "auth_session", "sensitive_leak", "input_validation"]


def retest_scan_run(
    db: Session,
    auth: AuthContext,
    project_id: int,
    run_id: int,
    override: SecurityExecuteRequest | None = None,
) -> TestRunOut:
    """复用历史扫描配置与安全边界重新执行一次安全扫描。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    src_run = db.scalar(
        select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == "security")
    )
    if src_run is None:
        raise AppError(404, "RUN_NOT_FOUND", "历史安全扫描记录不存在")
    config_id, orig_checks = _resolve_run_config_and_checks(db, project_id, src_run)
    eff_override = override
    if eff_override is None and orig_checks:
        eff_override = SecurityExecuteRequest(check_types=orig_checks)  # type: ignore[arg-type]
    elif eff_override is not None and eff_override.check_types is None and orig_checks:
        eff_override = eff_override.model_copy(update={"check_types": orig_checks})

    new_run = execute_scan(db, auth, project_id, config_id, override=eff_override)
    record_audit(
        db,
        action="security.scan.retest",
        resource_type="test_run",
        resource_id=new_run.id,
        summary=f"基于历史扫描 #{run_id} 触发重测 -> Run #{new_run.id}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return new_run


def retest_finding(
    db: Session,
    auth: AuthContext,
    project_id: int,
    finding_id: int,
    override: SecurityExecuteRequest | None = None,
) -> SecurityFindingRetestOut:
    """针对单条安全发现触发精准重测，并判定该漏洞是否仍然检出或已修复。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    finding = db.scalar(
        select(SecurityFinding).where(SecurityFinding.id == finding_id, SecurityFinding.project_id == project_id)
    )
    if finding is None:
        raise AppError(404, "FINDING_NOT_FOUND", "安全发现不存在")
    config_id = finding.scan_config_id
    if config_id is None:
        src_run = db.get(TestRun, finding.run_id)
        if src_run is not None:
            config_id, _ = _resolve_run_config_and_checks(db, project_id, src_run)
    if config_id is None:
        raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "该安全发现未关联有效扫描配置，无法重测")
    cfg = db.scalar(
        select(SecurityScanConfig).where(SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id)
    )
    if cfg is None:
        raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "关联安全扫描配置已不存在")

    checks_to_run = (
        list(override.check_types) if (override and override.check_types) else _infer_finding_checks(cfg, finding)
    )
    eff_override = (
        override.model_copy(update={"check_types": checks_to_run})
        if override is not None
        else SecurityExecuteRequest(check_types=checks_to_run)  # type: ignore[arg-type]
    )
    new_run = execute_scan(db, auth, project_id, config_id, override=eff_override)

    target_hash = finding_key_hash(finding.title, finding.cwe_id, finding.url)
    detected_hashes = set((new_run.summary_json or {}).get("detected_key_hashes") or [])
    still_present = target_hash in detected_hashes
    job = db.get(Job, new_run.job_id) if new_run.job_id else None
    scan_succeeded = job is not None and job.status == "succeeded"
    remediated = scan_succeeded and not still_present

    record_audit(
        db,
        action="security.finding.retest",
        resource_type="security_finding",
        resource_id=finding.id,
        summary=f"重测安全发现 #{finding.id} -> Run #{new_run.id}（remediated={remediated}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return SecurityFindingRetestOut(
        run=new_run,
        finding_id=finding.id,
        source_run_id=finding.run_id,
        scan_config_id=config_id,
        check_types_used=[str(c) for c in checks_to_run],
        still_present=still_present,
        remediated=remediated,
    )
