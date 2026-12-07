"""执行集、用例执行绑定与代码优先自动化资产（发现/结果导入/改名对账）路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.test_management.schemas.execution import (
    AutomationAliasRequest,
    AutomationBulkReviewRequest,
    AutomationIngestOut,
    AutomationTestOut,
    ExecutionLinkCreate,
    ExecutionLinkOut,
    ExecutionLinkUpdate,
    ExecutionSetCreate,
    ExecutionSetDetailOut,
    ExecutionSetOut,
    ExecutionSetUpdate,
)
from app.modules.test_management.services.automation_ingest_service import AutomationIngestService
from app.modules.test_management.services.automation_reconcile_service import AutomationReconcileService
from app.modules.test_management.services.execution_link_service import ExecutionLinkService
from app.modules.test_management.services.execution_set_service import ExecutionSetService

router = APIRouter(tags=["test_management"])
MAX_RESULT_UPLOAD_BYTES = 64 * 1024 * 1024


@router.get("/projects/{project_id}/execution-sets", response_model=list[ExecutionSetOut])
def list_execution_sets(
    project_id: int, include_archived: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> list[ExecutionSetOut]:
    return ExecutionSetService.list_sets(db, auth, project_id, include_archived=include_archived)


@router.post("/projects/{project_id}/execution-sets", response_model=ExecutionSetDetailOut, status_code=201)
def create_execution_set(
    project_id: int, body: ExecutionSetCreate,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionSetDetailOut:
    return ExecutionSetService.create_set(db, auth, project_id, body)


@router.get("/projects/{project_id}/execution-sets/{set_id}", response_model=ExecutionSetDetailOut)
def get_execution_set(
    project_id: int, set_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionSetDetailOut:
    return ExecutionSetService.get_set(db, auth, project_id, set_id)


@router.patch("/projects/{project_id}/execution-sets/{set_id}", response_model=ExecutionSetDetailOut)
def update_execution_set(
    project_id: int, set_id: int, body: ExecutionSetUpdate,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionSetDetailOut:
    return ExecutionSetService.update_set(db, auth, project_id, set_id, body)


@router.post("/projects/{project_id}/execution-sets/{set_id}/archive", response_model=ExecutionSetOut)
def archive_execution_set(
    project_id: int, set_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionSetOut:
    return ExecutionSetService.set_archived(db, auth, project_id, set_id, True)


@router.post("/projects/{project_id}/execution-sets/{set_id}/restore", response_model=ExecutionSetOut)
def restore_execution_set(
    project_id: int, set_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionSetOut:
    return ExecutionSetService.set_archived(db, auth, project_id, set_id, False)


@router.get("/projects/{project_id}/test-cases/{case_id}/execution-links", response_model=list[ExecutionLinkOut])
def list_execution_links(
    project_id: int, case_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> list[ExecutionLinkOut]:
    return ExecutionLinkService.list_links(db, auth, project_id, case_id)


@router.post("/projects/{project_id}/test-cases/{case_id}/execution-links", response_model=ExecutionLinkOut, status_code=201)
def create_execution_link(
    project_id: int, case_id: int, body: ExecutionLinkCreate,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionLinkOut:
    return ExecutionLinkService.create_link(db, auth, project_id, case_id, body)


@router.patch("/projects/{project_id}/test-cases/{case_id}/execution-links/{link_id}", response_model=ExecutionLinkOut)
def update_execution_link(
    project_id: int, case_id: int, link_id: int, body: ExecutionLinkUpdate,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> ExecutionLinkOut:
    return ExecutionLinkService.update_link(db, auth, project_id, case_id, link_id, body)


@router.delete("/projects/{project_id}/test-cases/{case_id}/execution-links/{link_id}")
def delete_execution_link(
    project_id: int, case_id: int, link_id: int,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ExecutionLinkService.delete_link(db, auth, project_id, case_id, link_id)


@router.get("/projects/{project_id}/automation-tests", response_model=PaginatedResponse[AutomationTestOut])
def list_automation_tests(
    project_id: int, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    keyword: str | None = Query(default=None), source_key: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> PaginatedResponse[AutomationTestOut]:
    items, total = AutomationIngestService.list_tests(
        db, auth, project_id, keyword=keyword, source_key=source_key, page=page, page_size=page_size)
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("/projects/{project_id}/automation-tests/ingest", response_model=AutomationIngestOut, status_code=201)
async def ingest_automation_results(
    project_id: int, file: UploadFile = File(...), source_key: str = Form(...), run_identity: str = Form(...),
    git_sha: str = Form(""), branch: str = Form(""), allow_amendment: bool = Form(False),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> AutomationIngestOut:
    payload = await file.read(MAX_RESULT_UPLOAD_BYTES + 1)
    if len(payload) > MAX_RESULT_UPLOAD_BYTES:
        raise AppError(413, "AUTOMATION_RESULT_TOO_LARGE", "结果文件超过 64MB")
    return AutomationIngestService.ingest_upload(
        db, auth, project_id, filename=file.filename or "", payload=payload, source_key=source_key,
        run_identity=run_identity, git_sha=git_sha[:64], branch=branch[:160], allow_amendment=allow_amendment)


@router.get("/projects/{project_id}/automation-tests/ingestions")
def list_automation_ingestions(
    project_id: int, limit: int = Query(30, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return AutomationReconcileService.list_ingestions(db, auth, project_id, limit=limit)


@router.post("/projects/{project_id}/automation-tests/reconcile-legacy")
def reconcile_legacy_automation_assets(
    project_id: int, dry_run: bool = Query(True),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return AutomationReconcileService.reconcile_legacy_pipeline_assets(db, auth, project_id, dry_run=dry_run)


@router.get("/projects/{project_id}/automation-tests/label-links")
def list_automation_label_links(
    project_id: int, coverage_role: str | None = Query("partial"),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return AutomationReconcileService.list_label_links(db, auth, project_id, coverage_role=coverage_role)


@router.post("/projects/{project_id}/automation-tests/bulk-review-links")
def bulk_review_automation_links(
    project_id: int, body: AutomationBulkReviewRequest,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return AutomationReconcileService.bulk_review_label_links(
        db, auth, project_id,
        link_ids=body.link_ids, coverage_role=body.coverage_role,
        is_required=body.is_required, reason=body.reason,
    )


@router.post("/projects/{project_id}/automation-tests/{test_id}/alias", response_model=AutomationTestOut)
def alias_automation_test(
    project_id: int, test_id: int, body: AutomationAliasRequest,
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> AutomationTestOut:
    return AutomationIngestService.mark_alias(db, auth, project_id, test_id, body.target_id)
