"""知识中心证据摘要与后台任务 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.knowledge.summaries.jobs import (
    cancel_summary_job,
    continue_summary_job,
    enqueue_summary_job,
    get_summary_job,
    preview_summary_job,
    retry_summary_job,
)
from app.modules.knowledge.summaries.review import list_summaries, review_summary
from app.modules.knowledge.summaries.schemas import (
    KnowledgeSummaryOut,
    SummaryJobContinueRequest,
    SummaryJobCreateRequest,
    SummaryJobOut,
    SummaryJobPreviewOut,
    SummaryJobPreviewRequest,
    SummaryListOut,
    SummaryReviewRequest,
)

router = APIRouter(tags=["knowledge-summaries"])


@router.get("/projects/{project_id}/knowledge/summaries", response_model=SummaryListOut)
def list_project_summaries(
    project_id: int,
    scope_type: str | None = Query(None),
    scope_key: str | None = Query(None),
    knowledge_base_id: int | None = Query(None),
    document_id: int | None = Query(None),
    section_id: int | None = Query(None),
    generation_status: str | None = Query(None),
    review_status: str | None = Query(None),
    current_only: bool = Query(True),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryListOut:
    """分页查询项目内知识摘要当前态与历史修订。"""
    return list_summaries(
        db,
        auth,
        project_id,
        scope_type=scope_type,
        scope_key=scope_key,
        knowledge_base_id=knowledge_base_id,
        document_id=document_id,
        section_id=section_id,
        generation_status=generation_status,
        review_status=review_status,
        current_only=current_only,
        page=page,
        page_size=page_size,
    )


@router.post("/projects/{project_id}/knowledge/summary-jobs/preview", response_model=SummaryJobPreviewOut)
def preview_project_summary_job(
    project_id: int,
    body: SummaryJobPreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobPreviewOut:
    """零模型调用预览摘要范围、批量上限与 Token 预算。"""
    return preview_summary_job(db, auth, project_id, body)


@router.post(
    "/projects/{project_id}/knowledge/summary-jobs",
    response_model=SummaryJobOut,
    status_code=status.HTTP_201_CREATED,
)
def create_project_summary_job(
    project_id: int,
    body: SummaryJobCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobOut:
    """幂等入队知识摘要后台任务。"""
    return enqueue_summary_job(db, auth, project_id, body)


@router.get("/projects/{project_id}/knowledge/summary-jobs/{job_id}", response_model=SummaryJobOut)
def get_project_summary_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobOut:
    """查询摘要任务执行状态、覆盖度与脱敏用量。"""
    return get_summary_job(db, auth, project_id, job_id)


@router.post("/projects/{project_id}/knowledge/summary-jobs/{job_id}/cancel", response_model=SummaryJobOut)
def cancel_project_summary_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobOut:
    """取消排队中或运行中的摘要任务。"""
    return cancel_summary_job(db, auth, project_id, job_id)


@router.post("/projects/{project_id}/knowledge/summary-jobs/{job_id}/retry", response_model=SummaryJobOut)
def retry_project_summary_job(
    project_id: int,
    job_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobOut:
    """重试已失败、已取消或超时的摘要任务。"""
    return retry_summary_job(db, auth, project_id, job_id)


@router.post(
    "/projects/{project_id}/knowledge/summary-jobs/{job_id}/continue",
    response_model=SummaryJobOut,
    status_code=status.HTTP_201_CREATED,
)
def continue_project_summary_job(
    project_id: int,
    job_id: int,
    body: SummaryJobContinueRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SummaryJobOut:
    """对存在剩余批次的摘要任务发起幂等续跑。"""
    return continue_summary_job(
        db,
        auth,
        project_id,
        job_id,
        body or SummaryJobContinueRequest(),
    )


@router.post(
    "/projects/{project_id}/knowledge/summaries/{summary_id}/review",
    response_model=KnowledgeSummaryOut,
)
def review_project_summary(
    project_id: int,
    summary_id: int,
    body: SummaryReviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> KnowledgeSummaryOut:
    """对摘要执行人工审核通过或驳回（带乐观锁校验）。"""
    row = review_summary(
        db,
        auth,
        project_id,
        summary_id,
        decision=body.decision,
        comment=body.comment,
        expected_review_revision=body.expected_review_revision,
    )
    return KnowledgeSummaryOut.model_validate(row)
