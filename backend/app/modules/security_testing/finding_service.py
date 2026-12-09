"""安全发现指纹去重、脱敏证据归档、缺陷草稿生成与人工复核转缺陷服务。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.defect_service import DefectService
from app.modules.defects.schemas import DefectCreate, DefectOut
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.security_testing.guardrails import ScanFindingCandidate, redact_sensitive_text
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.security_testing.schemas import SecurityDefectDraftOut
from app.modules.system.service import record_audit

_RISK_PRIORITY_MAP = {"critical": "P0", "high": "P1", "medium": "P2", "low": "P3", "info": "P3"}
_RISK_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def deduplicate_candidates(
    db: Session,
    project_id: int,
    candidates: list[ScanFindingCandidate],
) -> tuple[list[ScanFindingCandidate], int]:
    """对同批次候选发现及同项目已有未误报发现执行指纹去重。"""
    existing_rows = db.scalars(
        select(SecurityFinding).where(
            SecurityFinding.project_id == project_id,
            SecurityFinding.review_status != "false_positive",
        )
    ).all()
    existing_keys = {(row.title.lower(), row.cwe_id.lower(), row.url.lower()) for row in existing_rows}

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


def _save_scan_artifacts(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    target_url: str,
    scan_mode: str,
    engines_used: dict[str, str],
    requests_sent: int,
    dedup_count: int,
    transcripts: list[dict[str, Any]],
    persisted_findings: list[SecurityFinding],
) -> list[int]:
    artifact_ids: list[int] = []
    if transcripts:
        art_t = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run_id,
            kind="log",
            filename="security_http_transcripts.json",
            content=json.dumps(transcripts, ensure_ascii=False, indent=2).encode("utf-8"),
            content_type="application/json",
        )
        artifact_ids.append(art_t.id)

    evidence_bundle = {
        "target": target_url,
        "scan_mode": scan_mode,
        "engines_used": engines_used,
        "requests_sent": requests_sent,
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
        run_id=run_id,
        kind="report",
        filename="security_findings_evidence.json",
        content=json.dumps(evidence_bundle, ensure_ascii=False, indent=2).encode("utf-8"),
        content_type="application/json",
    )
    artifact_ids.append(art_e.id)
    return artifact_ids


def finding_key_hash(title: str, cwe_id: str, url: str) -> str:
    """计算安全发现的稳定脱敏指纹哈希（用于重测验证是否消除）。"""
    raw = f"{title.strip().lower()}|{cwe_id.strip().lower()}|{url.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _persist_unique_findings(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    scan_config_id: int,
    all_candidates: list[ScanFindingCandidate],
) -> tuple[list[SecurityFinding], int]:
    unique_candidates, dedup_count = deduplicate_candidates(db, project_id, all_candidates)
    persisted: list[SecurityFinding] = []
    for cand in unique_candidates:
        row = SecurityFinding(
            project_id=project_id,
            run_id=run_id,
            scan_config_id=scan_config_id,
            title=cand.title[:255],
            risk_level=cand.risk_level,
            cwe_id=cand.cwe_id[:32],
            url=cand.url[:1000],
            evidence=redact_sensitive_text(cand.evidence, 1200),
            remediation=redact_sensitive_text(cand.remediation, 1200),
        )
        db.add(row)
        persisted.append(row)
    db.flush()
    return persisted, dedup_count


def finalize_scan_findings_and_report(
    db: Session,
    auth: AuthContext,
    *,
    org_id: int,
    project_id: int,
    cfg: SecurityScanConfig,
    job: Job,
    run: TestRun,
    target_url: str,
    all_candidates: list[ScanFindingCandidate],
    transcripts: list[dict[str, Any]],
    engines_used: dict[str, str],
    requests_sent: int,
    scan_outcome: str,
    scan_error: str,
    elapsed_ms: int,
) -> TestRunOut:
    """持久化去重后的安全发现、归档脱敏证据包、完结 Run/Job 并生成安全报告。"""
    persisted_findings, dedup_count = _persist_unique_findings(
        db, project_id=project_id, run_id=run.id, scan_config_id=cfg.id, all_candidates=all_candidates
    )
    artifact_ids = _save_scan_artifacts(
        db,
        project_id=project_id,
        run_id=run.id,
        target_url=target_url,
        scan_mode=cfg.scan_mode,
        engines_used=engines_used,
        requests_sent=requests_sent,
        dedup_count=dedup_count,
        transcripts=transcripts,
        persisted_findings=persisted_findings,
    )
    risk_breakdown = {lvl: sum(1 for f in persisted_findings if f.risk_level == lvl) for lvl in _RISK_ORDER}
    detected_hashes = sorted({finding_key_hash(c.title, c.cwe_id, c.url) for c in all_candidates})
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
            "requests_sent": requests_sent,
            "artifact_ids": artifact_ids,
            "elapsed_ms": elapsed_ms,
            "detected_key_hashes": detected_hashes,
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
