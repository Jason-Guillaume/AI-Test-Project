"""流水线清单（服务端筛选分页 + 真实汇总）与生命周期（归档/恢复/复制）路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.automation.pipeline_lifecycle_service import PipelineLifecycleService
from app.modules.automation.schemas import PipelineOut

router = APIRouter(tags=["automation"])


@router.get("/projects/{project_id}/pipelines/inventory")
def pipeline_inventory(
    project_id: int,
    keyword: str | None = Query(default=None, max_length=120),
    status: str | None = Query(default=None, pattern="^(draft|published|archived)$"),
    scheduled: bool | None = Query(default=None),
    include_archived: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return PipelineLifecycleService.inventory(
        db, auth, project_id, keyword=keyword, status=status, scheduled=scheduled,
        include_archived=include_archived, page=page, page_size=page_size,
    )


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/archive")
def archive_pipeline(
    project_id: int, pipeline_id: int, cancel_active: bool = Query(False),
    auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> dict[str, Any]:
    out = PipelineLifecycleService.archive(db, auth, project_id, pipeline_id, cancel_active=cancel_active)
    return {**out, "pipeline": out["pipeline"].model_dump(mode="json")}


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/restore", response_model=PipelineOut)
def restore_pipeline(
    project_id: int, pipeline_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> PipelineOut:
    return PipelineLifecycleService.restore(db, auth, project_id, pipeline_id)


@router.post("/projects/{project_id}/pipelines/{pipeline_id}/duplicate", response_model=PipelineOut, status_code=201)
def duplicate_pipeline(
    project_id: int, pipeline_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db),
) -> PipelineOut:
    return PipelineLifecycleService.duplicate(db, auth, project_id, pipeline_id)
