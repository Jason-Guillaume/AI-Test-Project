"""业务系统安全测试 REST API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.security_testing.schemas import (
    ActiveScanApprovalRequest,
    FindingReviewRequest,
    SecurityDefectDraftOut,
    SecurityEnginesStatusOut,
    SecurityExecuteRequest,
    SecurityFindingOut,
    SecurityFindingRetestOut,
    SecurityScanConfigCloneRequest,
    SecurityScanConfigCreate,
    SecurityScanConfigOut,
    SecurityScanConfigUpdate,
)
from app.modules.security_testing.service import SecurityTestingService

router = APIRouter(tags=["security_testing"])


@router.get("/projects/{project_id}/security-testing/engines", response_model=SecurityEnginesStatusOut)
def get_security_engines_status(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityEnginesStatusOut:
    return SecurityTestingService.get_engines_status(db, auth, project_id)


@router.get("/projects/{project_id}/security-scans", response_model=list[SecurityScanConfigOut])
def list_scan_configs(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[SecurityScanConfigOut]:
    return [SecurityScanConfigOut.model_validate(c) for c in SecurityTestingService.list_configs(db, auth, project_id)]


@router.post("/projects/{project_id}/security-scans", response_model=SecurityScanConfigOut, status_code=status.HTTP_201_CREATED)
def create_scan_config(
    project_id: int,
    body: SecurityScanConfigCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityScanConfigOut:
    return SecurityScanConfigOut.model_validate(
        SecurityTestingService.create_config(db, auth, project_id, body.model_dump())
    )


@router.patch("/projects/{project_id}/security-scans/{config_id}", response_model=SecurityScanConfigOut)
def update_scan_config(
    project_id: int,
    config_id: int,
    body: SecurityScanConfigUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityScanConfigOut:
    return SecurityScanConfigOut.model_validate(
        SecurityTestingService.update_config(db, auth, project_id, config_id, body)
    )


@router.delete("/projects/{project_id}/security-scans/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_scan_config(
    project_id: int,
    config_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Response:
    SecurityTestingService.delete_config(db, auth, project_id, config_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/projects/{project_id}/security-scans/{config_id}/clone", response_model=SecurityScanConfigOut, status_code=status.HTTP_201_CREATED)
def clone_scan_config(
    project_id: int,
    config_id: int,
    body: SecurityScanConfigCloneRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityScanConfigOut:
    return SecurityScanConfigOut.model_validate(
        SecurityTestingService.clone_config(db, auth, project_id, config_id, new_name=body.name if body else None)
    )


@router.post("/projects/{project_id}/security-scans/{config_id}/approve-active", response_model=SecurityScanConfigOut)
def approve_active_scan(
    project_id: int,
    config_id: int,
    body: ActiveScanApprovalRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityScanConfigOut:
    return SecurityScanConfigOut.model_validate(
        SecurityTestingService.approve_active_scan(db, auth, project_id, config_id, body)
    )


@router.post("/projects/{project_id}/security-scans/{config_id}/execute", response_model=TestRunOut)
def execute_scan(
    project_id: int,
    config_id: int,
    body: SecurityExecuteRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return SecurityTestingService.execute_scan(db, auth, project_id, config_id, override=body)


@router.post("/projects/{project_id}/security-scans/runs/{run_id}/cancel")
def cancel_security_scan_run(
    project_id: int,
    run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return SecurityTestingService.cancel_run(db, auth, project_id, run_id)


@router.post("/projects/{project_id}/security-scans/runs/{run_id}/retest", response_model=TestRunOut)
def retest_security_scan_run(
    project_id: int,
    run_id: int,
    body: SecurityExecuteRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return SecurityTestingService.retest_scan_run(db, auth, project_id, run_id, override=body)


@router.get("/projects/{project_id}/security-findings", response_model=list[SecurityFindingOut])
def list_findings(
    project_id: int,
    risk_level: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    run_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[SecurityFindingOut]:
    return [
        SecurityFindingOut.model_validate(f)
        for f in SecurityTestingService.list_findings(
            db, auth, project_id, risk_level=risk_level, review_status=review_status, run_id=run_id
        )
    ]


@router.get("/projects/{project_id}/security-findings/{finding_id}/defect-draft", response_model=SecurityDefectDraftOut)
def get_finding_defect_draft(
    project_id: int,
    finding_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityDefectDraftOut:
    return SecurityTestingService.build_defect_draft(db, auth, project_id, finding_id)


@router.post("/projects/{project_id}/security-findings/{finding_id}/review", response_model=SecurityFindingOut)
def review_finding(
    project_id: int,
    finding_id: int,
    body: FindingReviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityFindingOut:
    finding, _ = SecurityTestingService.review_and_convert_to_defect(
        db,
        auth,
        project_id,
        finding_id,
        review_status=body.review_status,
        convert_to_defect=body.convert_to_defect,
        defect_title=body.defect_title,
        defect_severity=body.defect_severity,
        assignee_user_id=body.assignee_user_id,
    )
    return SecurityFindingOut.model_validate(finding)


@router.post("/projects/{project_id}/security-findings/{finding_id}/retest", response_model=SecurityFindingRetestOut)
def retest_security_finding(
    project_id: int,
    finding_id: int,
    body: SecurityExecuteRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SecurityFindingRetestOut:
    return SecurityTestingService.retest_finding(db, auth, project_id, finding_id, override=body)
