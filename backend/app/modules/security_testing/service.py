"""授权业务安全测试业务编排服务入口（向后兼容外观）。

实际职责拆分如下：
- config_service.py：授权范围校验、扫描配置 CRUD 与主动扫描人工审批；
- scan_executor.py：受控安全扫描任务执行与取消控制；
- finding_service.py：安全发现指纹去重、脱敏证据归档、缺陷草稿与人工复核转缺陷。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.defects.schemas import DefectOut
from app.modules.execution.schemas import TestRunOut
from app.modules.security_testing import config_service, finding_service, scan_executor
from app.modules.security_testing.finding_service import deduplicate_candidates as _deduplicate_candidates
from app.modules.security_testing.models import SecurityFinding, SecurityScanConfig
from app.modules.security_testing.scan_executor import resolve_credential_headers as _resolve_credential_headers
from app.modules.security_testing.schemas import (
    ActiveScanApprovalRequest,
    SecurityDefectDraftOut,
    SecurityEnginesStatusOut,
    SecurityExecuteRequest,
    SecurityScanConfigUpdate,
)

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
