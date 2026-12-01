"""安全测试 REST API 路由。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.security_testing.service import SecurityTestingService

router = APIRouter(tags=["security_testing"])


class SecurityScanConfigCreate(BaseModel):
    target_id: int
    environment_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    scan_mode: Literal["passive", "active"] = "passive"
    auth_credential_id: int | None = None
    zap_api_url: str = ""
    options: dict[str, Any] = Field(default_factory=dict)


class SecurityScanConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    target_id: int
    environment_id: int | None = None
    name: str
    scan_mode: str
    created_at: datetime


class SecurityFindingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    run_id: int
    title: str
    risk_level: str
    cwe_id: str
    url: str
    evidence: str
    remediation: str
    review_status: str
    defect_id: int | None = None
    created_at: datetime


class FindingReviewRequest(BaseModel):
    review_status: Literal["confirmed", "false_positive"]
    convert_to_defect: bool = False


@router.get("/projects/{project_id}/security-scans", response_model=list[SecurityScanConfigOut])
def list_scan_configs(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[SecurityScanConfigOut]:
    return [SecurityScanConfigOut.model_validate(c) for c in SecurityTestingService.list_configs(db, auth, project_id)]


@router.post("/projects/{project_id}/security-scans", response_model=SecurityScanConfigOut, status_code=status.HTTP_201_CREATED)
def create_scan_config(project_id: int, body: SecurityScanConfigCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> SecurityScanConfigOut:
    return SecurityScanConfigOut.model_validate(SecurityTestingService.create_config(db, auth, project_id, body.model_dump()))


@router.post("/projects/{project_id}/security-scans/{config_id}/execute", response_model=TestRunOut)
def execute_scan(project_id: int, config_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return SecurityTestingService.execute_scan(db, auth, project_id, config_id)


@router.get("/projects/{project_id}/security-findings", response_model=list[SecurityFindingOut])
def list_findings(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[SecurityFindingOut]:
    return [SecurityFindingOut.model_validate(f) for f in SecurityTestingService.list_findings(db, auth, project_id)]


@router.post("/projects/{project_id}/security-findings/{finding_id}/review", response_model=SecurityFindingOut)
def review_finding(project_id: int, finding_id: int, body: FindingReviewRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> SecurityFindingOut:
    finding, _ = SecurityTestingService.review_and_convert_to_defect(
        db, auth, project_id, finding_id, review_status=body.review_status, convert_to_defect=body.convert_to_defect
    )
    return SecurityFindingOut.model_validate(finding)
