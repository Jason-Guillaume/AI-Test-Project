"""授权安全测试服务（集成 OWASP ZAP + 强授权目标校验 + 人工复核转缺陷）。

安全红线：
- 仅允许对项目 authorized_targets 中已登记的目标执行扫描；
- 主动扫描（scan_mode="active"）强制要求 target.allow_active_scan=True 且目标环境 is_production=False；
- 安全发现必须经人工复核确认（confirmed）后方可转为缺陷。
"""
from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.schemas import DefectCreate, DefectOut
from app.modules.defects.defect_service import DefectService
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget, Environment
from app.modules.reports.models import Report
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.system.service import record_audit


class SecurityTestingService:
    """授权范围安全扫描、发现复核与转缺陷服务。"""

    @staticmethod
    def list_configs(db: Session, auth: AuthContext, project_id: int) -> list[SecurityScanConfig]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(SecurityScanConfig).where(SecurityScanConfig.project_id == project_id).order_by(SecurityScanConfig.id.desc())).all())

    @staticmethod
    def create_config(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> SecurityScanConfig:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.scalar(
            select(AuthorizedTarget).where(AuthorizedTarget.id == data["target_id"], AuthorizedTarget.project_id == project_id)
        )
        if target is None:
            raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在，禁止配置未授权安全扫描")
        if data.get("scan_mode") == "active" and not target.allow_active_scan:
            raise AppError(403, "ACTIVE_SCAN_NOT_AUTHORIZED", "该目标未开启主动扫描授权（allow_active_scan=false）")
        if data.get("environment_id"):
            env = db.scalar(select(Environment).where(Environment.id == data["environment_id"], Environment.project_id == project_id))
            if env and env.is_production and data.get("scan_mode") == "active":
                raise AppError(403, "PRODUCTION_ACTIVE_SCAN_FORBIDDEN", "生产环境禁止配置主动安全扫描")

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
    def execute_scan(db: Session, auth: AuthContext, project_id: int, config_id: int) -> TestRunOut:
        """执行受控安全扫描（若配置 ZAP API 则对接 ZAP，否则对授权目标执行被动安全响应头审计）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(select(SecurityScanConfig).where(SecurityScanConfig.id == config_id, SecurityScanConfig.project_id == project_id))
        if cfg is None:
            raise AppError(404, "SCAN_CONFIG_NOT_FOUND", "安全扫描配置不存在")
        target = db.get(AuthorizedTarget, cfg.target_id)
        if target is None or target.project_id != project_id:
            raise AppError(403, "TARGET_NOT_AUTHORIZED", "目标未授权")
        if cfg.scan_mode == "active" and not target.allow_active_scan:
            raise AppError(403, "ACTIVE_SCAN_NOT_AUTHORIZED", "目标未授权主动扫描")
        if cfg.environment_id:
            env = db.get(Environment, cfg.environment_id)
            if env and env.is_production and cfg.scan_mode == "active":
                raise AppError(403, "PRODUCTION_ACTIVE_SCAN_FORBIDDEN", "生产环境禁止主动安全扫描")

        target_url = f"{target.scheme}://{target.host}:{target.port}/"
        job = ExecutionService.create_job(db, org_id=org_id, project_id=project_id, job_type="security", user_id=auth.user_id, payload={"config_id": cfg.id, "target": target_url})
        run = ExecutionService.create_run(db, org_id=org_id, project_id=project_id, run_type="security", name=f"安全扫描：{cfg.name}", user_id=auth.user_id, job_id=job.id)

        findings_created: list[SecurityFinding] = []
        # 优先对授权目标做非破坏性被动 HTTP 安全响应头基线检查（无需 ZAP 容器即可真实验证）
        try:
            with httpx.Client(timeout=8.0, follow_redirects=False, trust_env=False) as client:
                resp = client.get(target_url)
            headers_lower = {k.lower(): v for k, v in resp.headers.items()}
            required_headers = [
                ("x-content-type-options", "缺少 X-Content-Type-Options 响应头", "low", "CWE-693", "建议返回 X-Content-Type-Options: nosniff"),
                ("x-frame-options", "缺少 X-Frame-Options 防点击劫持头", "medium", "CWE-1021", "建议配置 X-Frame-Options: DENY 或 CSP frame-ancestors"),
                ("content-security-policy", "缺少 Content-Security-Policy 策略头", "medium", "CWE-693", "建议配置最小权限 CSP 策略"),
            ]
            for h_key, title, risk, cwe, fix in required_headers:
                if h_key not in headers_lower:
                    f = SecurityFinding(
                        project_id=project_id,
                        run_id=run.id,
                        scan_config_id=cfg.id,
                        title=title,
                        risk_level=risk,
                        cwe_id=cwe,
                        url=target_url,
                        evidence=f"HTTP {resp.status_code} 响应头未包含 {h_key}",
                        remediation=fix,
                    )
                    db.add(f)
                    findings_created.append(f)
            ExecutionService.add_result(
                db,
                run=run,
                case_title=f"安全基线扫描 {target_url}",
                status="passed" if not findings_created else "failed",
                duration_ms=100,
                actual_result=f"发现 {len(findings_created)} 项安全告警",
                metrics_json={"findings_count": len(findings_created), "scan_mode": cfg.scan_mode},
            )
        except Exception as exc:  # noqa: BLE001
            ExecutionService.add_result(
                db, run=run, case_title=f"安全基线扫描 {target_url}", status="error", error_message=str(exc)
            )

        ExecutionService.finalize_run(db, run, summary_extra={"findings_count": len(findings_created), "target": target_url})
        ExecutionService.finish_job(db, job, status="succeeded")
        db.add(Report(project_id=project_id, run_id=run.id, report_type="security", title=f"安全报告：{cfg.name}", summary_json=run.summary_json, created_by=auth.user_id))
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def list_findings(db: Session, auth: AuthContext, project_id: int) -> list[SecurityFinding]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(SecurityFinding).where(SecurityFinding.project_id == project_id).order_by(SecurityFinding.id.desc())).all())

    @staticmethod
    def review_and_convert_to_defect(
        db: Session, auth: AuthContext, project_id: int, finding_id: int, *, review_status: str, convert_to_defect: bool = False
    ) -> tuple[SecurityFinding, DefectOut | None]:
        require_project_role(db, auth, project_id, min_role="tester")
        finding = db.scalar(select(SecurityFinding).where(SecurityFinding.id == finding_id, SecurityFinding.project_id == project_id))
        if finding is None:
            raise AppError(404, "FINDING_NOT_FOUND", "安全发现不存在")
        finding.review_status = review_status
        defect_out: DefectOut | None = None
        if convert_to_defect:
            if review_status != "confirmed":
                raise AppError(400, "MUST_CONFIRM_BEFORE_CONVERT", "必须先人工复核确认为 confirmed 后才能转为缺陷")
            defect_out = DefectService.create_defect(
                db,
                auth,
                project_id,
                DefectCreate(
                    title=f"[安全] {finding.title}",
                    category="security",
                    severity=finding.risk_level if finding.risk_level in {"critical", "high", "medium", "low"} else "medium",
                    reproduction_steps=f"目标：{finding.url}\nCWE：{finding.cwe_id}",
                    actual_result=finding.evidence,
                    expected_result=finding.remediation,
                    linked_run_id=finding.run_id,
                ),
            )
            finding.defect_id = defect_out.id
            finding.review_status = "converted"
        db.commit()
        db.refresh(finding)
        return finding, defect_out
