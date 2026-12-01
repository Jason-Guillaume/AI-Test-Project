"""统一回收站 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.recycle_bin.schemas import (
    RecycleBatchRestoreRequest,
    RecycleBatchRestoreResponse,
    RecycleBinRecordOut,
    RecycleCleanupPolicyRequest,
    RecycleCleanupResult,
    RecyclePurgeApprovalOut,
    RecyclePurgeRequestCreate,
    RecyclePurgeReviewDecision,
)

router = APIRouter(tags=["recycle-bin"])


@router.get("/projects/{project_id}/recycle-bin", response_model=PaginatedResponse[RecycleBinRecordOut])
def list_recycle_bin_records(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    resource_type: str | None = Query(default=None),
    status_filter: str | None = Query(default="deleted", alias="status"),
    keyword: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[RecycleBinRecordOut]:
    return RecycleBinService.list_records(
        db,
        auth,
        project_id,
        page=page,
        page_size=page_size,
        resource_type=resource_type,
        status_filter=status_filter,
        keyword=keyword,
    )


@router.get("/projects/{project_id}/recycle-bin/resource-types", response_model=list[str])
def list_recycle_resource_types(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[str]:
    return RecycleBinService.list_registered_types(db, auth, project_id)


@router.post("/projects/{project_id}/recycle-bin/batch-restore", response_model=RecycleBatchRestoreResponse)
def batch_restore_recycle_records(
    project_id: int,
    body: RecycleBatchRestoreRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecycleBatchRestoreResponse:
    return RecycleBinService.batch_restore(db, auth, project_id, body)


@router.post(
    "/projects/{project_id}/recycle-bin/{record_id}/purge-request",
    response_model=RecyclePurgeApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
def request_recycle_purge(
    project_id: int,
    record_id: int,
    body: RecyclePurgeRequestCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecyclePurgeApprovalOut:
    return RecycleBinService.request_purge_approval(db, auth, project_id, record_id, body)


@router.get("/projects/{project_id}/recycle-bin/purge-approvals", response_model=list[RecyclePurgeApprovalOut])
def list_recycle_purge_approvals(
    project_id: int,
    status_filter: str | None = Query(default=None, alias="status"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[RecyclePurgeApprovalOut]:
    return RecycleBinService.list_purge_approvals(db, auth, project_id, status_filter=status_filter)


@router.post(
    "/projects/{project_id}/recycle-bin/purge-approvals/{approval_id}/review",
    response_model=RecyclePurgeApprovalOut,
)
def review_recycle_purge_approval(
    project_id: int,
    approval_id: int,
    body: RecyclePurgeReviewDecision,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecyclePurgeApprovalOut:
    return RecycleBinService.review_purge_approval(db, auth, project_id, approval_id, body)


@router.post("/projects/{project_id}/recycle-bin/cleanup", response_model=RecycleCleanupResult)
def cleanup_recycle_bin(
    project_id: int,
    body: RecycleCleanupPolicyRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecycleCleanupResult:
    return RecycleBinService.run_cleanup_policy(db, auth, project_id, body)
