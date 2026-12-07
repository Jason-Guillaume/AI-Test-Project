"""用例直接运行、手工结果登记、失败重跑、执行证据与覆盖口径、JUnit 导入路由（测试计划已下线，运行不再依赖计划）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.modules.execution.schemas import ArtifactOut, TestResultOut, TestRunOut
from app.modules.test_management.schemas.execution import (
    CaseRunPreviewOut,
    CaseRunRerunRequest,
    CaseRunSelection,
    CaseRunStart,
    ManualResultAmendRequest,
    ManualResultUpdate,
)
from app.modules.test_management.services.case_evidence_service import CaseEvidenceService
from app.modules.test_management.services.case_run_service import CaseRunService
from app.modules.test_management.services.import_export_service import ImportExportService

router = APIRouter(tags=["test_management"])


@router.post("/projects/{project_id}/case-runs/preview", response_model=CaseRunPreviewOut)
def preview_case_run(
    project_id: int, body: CaseRunSelection,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> CaseRunPreviewOut:
    return CaseRunService.preview(db, auth, project_id, body)


@router.get("/projects/{project_id}/case-runs/legacy-manifest-inventory")
def legacy_manifest_inventory(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    """仅项目 Owner 可调用的旧清单干跑盘点（不展示敏感值，不自动修改历史数据）。"""
    return CaseRunService.inventory_legacy_manifests(db, auth, project_id)


@router.post("/projects/{project_id}/case-runs", response_model=TestRunOut, status_code=201)
def start_case_run(
    project_id: int, body: CaseRunStart,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> TestRunOut:
    return CaseRunService.start(db, auth, project_id, body)


@router.patch("/projects/{project_id}/case-runs/{run_id}/results/{result_id}", response_model=TestResultOut)
def record_manual_result(
    project_id: int, run_id: int, result_id: int, body: ManualResultUpdate,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> TestResultOut:
    return CaseRunService.record_manual_result(db, auth, project_id, run_id, result_id, body)


@router.post("/projects/{project_id}/case-runs/{run_id}/results/{result_id}/amend", response_model=TestResultOut, status_code=201)
def amend_manual_result(
    project_id: int, run_id: int, result_id: int, body: ManualResultAmendRequest,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> TestResultOut:
    return CaseRunService.amend_manual_result(db, auth, project_id, run_id, result_id, body)


@router.post("/projects/{project_id}/case-runs/{run_id}/results/{result_id}/attachments", response_model=ArtifactOut, status_code=201)
async def upload_manual_attachment(
    project_id: int, run_id: int, result_id: int, file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ArtifactOut:
    raw = await file.read(10 * 1024 * 1024 + 1)
    if len(raw) > 10 * 1024 * 1024:
        raise AppError(413, "ATTACHMENT_TOO_LARGE", "手工证据附件大小不能超过 10MB")
    return CaseRunService.upload_manual_attachment(
        db, auth, project_id, run_id, result_id,
        filename=file.filename or "evidence.bin", content=raw, content_type=file.content_type or "application/octet-stream",
    )


@router.post("/projects/{project_id}/case-runs/{run_id}/complete", response_model=TestRunOut)
def complete_case_run(
    project_id: int, run_id: int,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> TestRunOut:
    return CaseRunService.complete(db, auth, project_id, run_id)


@router.post("/projects/{project_id}/test-runs/{run_id}/rerun-failed", response_model=TestRunOut, status_code=201)
def rerun_failed_cases(
    project_id: int,
    run_id: int,
    body: CaseRunRerunRequest | None = Body(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return CaseRunService.rerun_failed(db, auth, project_id, run_id, body)


@router.get("/projects/{project_id}/test-cases/{case_id}/execution-history")
def case_execution_history(
    project_id: int,
    case_id: int,
    limit: int = Query(50, ge=1, le=200),
    environment_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return CaseEvidenceService.case_history(db, auth, project_id, case_id, limit=limit, environment_id=environment_id)


@router.get("/projects/{project_id}/case-execution-summary")
def case_execution_summary(
    project_id: int, case_ids: list[int] = Query(default_factory=list, max_length=200),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return CaseEvidenceService.execution_summary(db, auth, project_id, case_ids)


@router.get("/projects/{project_id}/test-coverage/execution")
def execution_coverage(
    project_id: int, days: int = Query(30, ge=1, le=365), environment_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return CaseEvidenceService.execution_coverage(db, auth, project_id, days=days, environment_id=environment_id)


@router.post("/projects/{project_id}/test-runs/import-junit", response_model=TestRunOut)
async def import_junit(
    project_id: int, file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> TestRunOut:
    return ImportExportService.import_junit_xml(db, auth, project_id, await file.read(), run_name=f"JUnit 导入：{file.filename}")
