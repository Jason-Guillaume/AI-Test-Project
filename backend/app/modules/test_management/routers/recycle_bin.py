"""统一软删除回收站与资源恢复路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.test_management.schemas.recycle_bin import (
    RecycleBinActionOut,
    RecycleBinActionRequest,
    RecycleBinItemOut,
    RecycleResourceType,
)
from app.modules.test_management.services.recycle_bin_service import RecycleBinService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/test-recycle-bin", response_model=list[RecycleBinItemOut])
def list_recycle_bin(
    project_id: int,
    resource_type: RecycleResourceType | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[RecycleBinItemOut]:
    return RecycleBinService.list_deleted(db, auth, project_id, resource_type=resource_type)


@router.post("/projects/{project_id}/test-recycle-bin/restore", response_model=RecycleBinActionOut)
def restore_recycle_bin(
    project_id: int,
    body: RecycleBinActionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecycleBinActionOut:
    return RecycleBinService.restore(db, auth, project_id, body)


@router.post("/projects/{project_id}/test-recycle-bin/purge", response_model=RecycleBinActionOut)
def purge_recycle_bin(
    project_id: int,
    body: RecycleBinActionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RecycleBinActionOut:
    return RecycleBinService.purge(db, auth, project_id, body)
