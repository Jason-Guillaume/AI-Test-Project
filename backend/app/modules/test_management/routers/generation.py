"""用例与测试点生成批次、草稿审核及正式入库路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.test_management.schemas.generation import (
    BatchCommitOut,
    BatchCommitRequest,
    BatchReviewRequest,
    CaseGenerationBatchCreate,
    CaseGenerationBatchDetailOut,
    CaseGenerationBatchOut,
)
from app.modules.test_management.services.generation_service import GenerationService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/generation-batches", response_model=list[CaseGenerationBatchOut])
def list_generation_batches(
    project_id: int,
    target_type: str | None = Query(default=None),
    requirement_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[CaseGenerationBatchOut]:
    return GenerationService.list_batches(
        db, auth, project_id, target_type=target_type, requirement_id=requirement_id
    )


@router.post(
    "/projects/{project_id}/generation-batches",
    response_model=CaseGenerationBatchDetailOut,
    status_code=status.HTTP_201_CREATED,
)
def create_generation_batch(
    project_id: int,
    body: CaseGenerationBatchCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CaseGenerationBatchDetailOut:
    return GenerationService.create_batch(db, auth, project_id, body)


@router.get("/projects/{project_id}/generation-batches/{batch_id}", response_model=CaseGenerationBatchDetailOut)
def get_generation_batch(
    project_id: int,
    batch_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CaseGenerationBatchDetailOut:
    return GenerationService.get_batch_detail(db, auth, project_id, batch_id)


@router.post("/projects/{project_id}/generation-batches/{batch_id}/review", response_model=CaseGenerationBatchDetailOut)
def review_generation_batch(
    project_id: int,
    batch_id: int,
    body: BatchReviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CaseGenerationBatchDetailOut:
    return GenerationService.review_drafts(db, auth, project_id, batch_id, body)


@router.post("/projects/{project_id}/generation-batches/{batch_id}/commit", response_model=BatchCommitOut)
def commit_generation_batch(
    project_id: int,
    batch_id: int,
    body: BatchCommitRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> BatchCommitOut:
    return GenerationService.commit_batch(db, auth, project_id, batch_id, body)
