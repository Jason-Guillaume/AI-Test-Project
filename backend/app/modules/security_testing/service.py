"""授权业务安全测试业务编排服务入口（向后兼容外观）。

实际职责拆分如下：
- config_service.py：授权范围校验、扫描配置 CRUD 与主动扫描人工审批；
- scan_executor.py：受控安全扫描任务执行与取消控制；
- finding_service.py：安全发现指纹去重、脱敏证据归档、缺陷草稿与人工复核转缺陷。
"""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.defects.schemas import DefectOut
from app.modules.execution.schemas import TestRunOut
from app.modules.projects.models import Credential
from app.modules.security_testing import config_service, finding_service, retest_service, scan_executor
from app.modules.security_testing.finding_service import deduplicate_candidates as _deduplicate_candidates
from app.modules.security_testing.guardrails import validate_active_scan_boundary
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.security_testing.scan_executor import resolve_credential_headers as _resolve_credential_headers
from app.modules.security_testing.schemas import (
    ActiveScanApprovalRequest,
    SecurityDefectDraftOut,
    SecurityEnginesStatusOut,
    SecurityExecuteRequest,
    SecurityFindingRetestOut,
    SecurityScanConfigUpdate,
)
from app.modules.security_testing.zap_client import validate_local_zap_url
from app.modules.system.service import record_audit

__all__ = [
    "SecurityTestingService",
    "_deduplicate_candidates",
    "_resolve_credential_headers",
]


class SecurityTestingService:
    """授权范围安全测试配置、审批、执行、去重归档、缺陷草稿与复核服务。"""

    @staticmethod
    def get_engines_status(db: Session, auth: AuthContext, project_id: int) -> SecurityEnginesStatusOut:
        return config_service.get_engines_status(db, auth, project_id)

    @staticmethod
    def list_configs(db: Session, auth: AuthContext, project_id: int) -> list[SecurityScanConfig]:
        return config_service.list_configs(db, auth, project_id)

    @staticmethod
    def create_config(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> SecurityScanConfig:
        return config_service.create_config(db, auth, project_id, data)

    @staticmethod
    def update_config(
        db: Session, auth: AuthContext, project_id: int, config_id: int, body: SecurityScanConfigUpdate
    ) -> SecurityScanConfig:
        return config_service.update_config(db, auth, project_id, config_id, body)

    @staticmethod
    def delete_config(db: Session, auth: AuthContext, project_id: int, config_id: int) -> None:
        config_service.delete_config(db, auth, project_id, config_id)

    @staticmethod
    def clone_config(
        db: Session, auth: AuthContext, project_id: int, config_id: int, *, new_name: str | None = None
    ) -> SecurityScanConfig:
        """克隆安全扫描配置，严格保留授权目标与非生产校验并剥离历史主动扫描审批状态。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        src, target, env_is_prod = config_service.load_config_and_target(db, project_id, config_id)
        cloned_options = copy.deepcopy(src.options or {})
        cloned_options.pop("active_scan_approval", None)
        validate_active_scan_boundary(
            scan_mode=src.scan_mode,
            target_allow_active=bool(target.allow_active_scan),
            env_is_production=env_is_prod,
            options=cloned_options,
            require_approval=False,
        )
        zap_url = validate_local_zap_url(src.zap_api_url) if src.zap_api_url else ""
        cred_id = src.auth_credential_id
        if cred_id is not None:
            cred = db.scalar(select(Credential.id).where(Credential.id == cred_id, Credential.project_id == project_id))
            if cred is None:
                cred_id = None
        cloned = SecurityScanConfig(
            project_id=project_id,
            target_id=target.id,
            environment_id=src.environment_id,
            name=(new_name or f"{src.name} 副本").strip()[:160],
            scan_mode=src.scan_mode,
            auth_credential_id=cred_id,
            zap_api_url=zap_url,
            options=cloned_options,
        )
        db.add(cloned)
        db.flush()
        record_audit(
            db, action="security.config.clone", resource_type="security_scan_config", resource_id=cloned.id,
            summary=f"克隆安全扫描配置：{src.name} -> {cloned.name}（target={target.id}, mode={cloned.scan_mode}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(cloned)
        return cloned

    @staticmethod
    def approve_active_scan(
        db: Session, auth: AuthContext, project_id: int, config_id: int, body: ActiveScanApprovalRequest
    ) -> SecurityScanConfig:
        return config_service.approve_active_scan(db, auth, project_id, config_id, body)

    @staticmethod
    def execute_scan(
        db: Session,
        auth: AuthContext,
        project_id: int,
        config_id: int,
        override: SecurityExecuteRequest | None = None,
    ) -> TestRunOut:
        return scan_executor.execute_scan(db, auth, project_id, config_id, override=override)

    @staticmethod
    def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        return scan_executor.cancel_run(db, auth, project_id, run_id)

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
        return finding_service.list_findings(
            db, auth, project_id, risk_level=risk_level, review_status=review_status, run_id=run_id
        )

    @staticmethod
    def build_defect_draft(db: Session, auth: AuthContext, project_id: int, finding_id: int) -> SecurityDefectDraftOut:
        return finding_service.build_defect_draft(db, auth, project_id, finding_id)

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
        return finding_service.review_and_convert_to_defect(
            db,
            auth,
            project_id,
            finding_id,
            review_status=review_status,
            convert_to_defect=convert_to_defect,
            defect_title=defect_title,
            defect_severity=defect_severity,
            assignee_user_id=assignee_user_id,
        )

    @staticmethod
    def retest_scan_run(
        db: Session,
        auth: AuthContext,
        project_id: int,
        run_id: int,
        override: SecurityExecuteRequest | None = None,
    ) -> TestRunOut:
        return retest_service.retest_scan_run(db, auth, project_id, run_id, override=override)

    @staticmethod
    def retest_finding(
        db: Session,
        auth: AuthContext,
        project_id: int,
        finding_id: int,
        override: SecurityExecuteRequest | None = None,
    ) -> SecurityFindingRetestOut:
        return retest_service.retest_finding(db, auth, project_id, finding_id, override=override)
