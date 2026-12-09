"""定时 CI 流水线运维端点：Runner 预检、Cron 预览、调度审计、飞书卡片预览/重发与分享链接。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.automation.models import Pipeline, PipelineRun, PipelineScheduleEvent
from app.modules.automation.pipeline_delivery import (
    build_public_allure_url,
    compose_run_feishu_card,
    ensure_run_public_share,
    resend_pipeline_delivery,
)
from app.modules.automation.preflight import run_runner_preflight
from app.modules.automation.scheduler import preview_cron_occurrences
from app.modules.automation.schemas import (
    CronPreviewOccurrence,
    CronPreviewRequest,
    CronPreviewResponse,
    PipelineScheduleEventOut,
    RunnerPreflightOut,
)
from app.modules.notifications.models import NotificationDelivery
from app.modules.reports.models import Report

router = APIRouter(tags=["automation"])


class PipelineDeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    channel_id: int | None = None
    pipeline_run_id: int | None = None
    delivery_key: str | None = None
    event_type: str
    payload_preview: str
    payload_json: dict[str, Any] = {}
    status: str
    http_status: int | None = None
    business_code: int | None = None
    business_message: str = ""
    attempt_count: int = 1
    error_message: str = ""
    last_attempt_at: datetime | None = None
    created_at: datetime


class PipelineCardPreviewOut(BaseModel):
    card: dict[str, Any]
    allure_report_url: str = ""


class PipelineRunShareLinkOut(BaseModel):
    share_token: str
    allure_report_url: str
    expires_at: datetime
    version_id: int | None = None


@router.get("/projects/{project_id}/pipelines/runner-preflight", response_model=RunnerPreflightOut)
def get_runner_preflight(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RunnerPreflightOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    return RunnerPreflightOut(**run_runner_preflight())


@router.post("/projects/{project_id}/pipelines/cron-preview", response_model=CronPreviewResponse)
def preview_pipeline_cron(
    project_id: int,
    body: CronPreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> CronPreviewResponse:
    require_project_role(db, auth, project_id, min_role="viewer")
    try:
        items = preview_cron_occurrences(body.cron, body.timezone, count=body.count)
        return CronPreviewResponse(
            valid=True,
            timezone=body.timezone,
            occurrences=[CronPreviewOccurrence(**item) for item in items],
        )
    except AppError as exc:
        return CronPreviewResponse(valid=False, timezone=body.timezone, error=exc.message)


@router.get("/projects/{project_id}/pipelines/{pipeline_id}/schedule-events", response_model=list[PipelineScheduleEventOut])
def list_pipeline_schedule_events(
    project_id: int,
    pipeline_id: int,
    limit: int = Query(30, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[PipelineScheduleEventOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows = db.scalars(_schedule_events_stmt(project_id, pipeline_id).order_by(PipelineScheduleEvent.id.desc()).limit(limit)).all()
    return [PipelineScheduleEventOut.model_validate(r) for r in rows]


def _schedule_events_stmt(project_id: int, pipeline_id: int) -> Select[Any]:
    return select(PipelineScheduleEvent).where(
        PipelineScheduleEvent.project_id == project_id, PipelineScheduleEvent.pipeline_id == pipeline_id,
    )


def _paged(db: Session, stmt: Select[Any], order_col: Any, page: int, page_size: int) -> tuple[list[Any], int]:
    """按 ID 倒序稳定分页，并返回同一筛选条件下的服务端总数。"""
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(stmt.order_by(order_col.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return list(rows), total


@router.get(
    "/projects/{project_id}/pipelines/{pipeline_id}/schedule-events/paged",
    response_model=PaginatedResponse[PipelineScheduleEventOut],
)
def list_pipeline_schedule_events_paged(
    project_id: int,
    pipeline_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PipelineScheduleEventOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows, total = _paged(db, _schedule_events_stmt(project_id, pipeline_id), PipelineScheduleEvent.id, page, page_size)
    items = [PipelineScheduleEventOut.model_validate(r) for r in rows]
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/card-preview", response_model=PipelineCardPreviewOut)
def preview_run_feishu_card(
    project_id: int,
    pipeline_run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineCardPreviewOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    p_run = db.scalar(
        select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
    )
    if p_run is None:
        raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
    pipe = db.get(Pipeline, p_run.pipeline_id)
    if pipe is None:
        raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")
    card, url = compose_run_feishu_card(db, pipe=pipe, p_run=p_run)
    return PipelineCardPreviewOut(card=card, allure_report_url=url)


@router.post("/projects/{project_id}/pipeline-runs/{pipeline_run_id}/share-link", response_model=PipelineRunShareLinkOut)
def create_run_share_link(
    project_id: int,
    pipeline_run_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineRunShareLinkOut:
    require_project_role(db, auth, project_id, min_role="tester")
    p_run = db.scalar(
        select(PipelineRun).where(PipelineRun.id == pipeline_run_id, PipelineRun.project_id == project_id)
    )
    if p_run is None:
        raise AppError(404, "PIPELINE_RUN_NOT_FOUND", "流水线执行记录不存在")
    if not p_run.report_id or not p_run.allure_version_id:
        raise AppError(400, "ALLURE_REPORT_UNAVAILABLE", "该次运行尚未生成可分享的 Allure 报告版本")
    pipe = db.get(Pipeline, p_run.pipeline_id)
    report = db.get(Report, p_run.report_id)
    if pipe is None or report is None:
        raise AppError(404, "REPORT_NOT_FOUND", "关联报告不存在")
    pub = ensure_run_public_share(db, pipe=pipe, p_run=p_run, report=report)
    db.commit()
    assert pub is not None
    return PipelineRunShareLinkOut(
        share_token=pub.share_token,
        allure_report_url=build_public_allure_url(pub.share_token, p_run.allure_version_id),
        expires_at=pub.expires_at,
        version_id=p_run.allure_version_id,
    )


@router.get("/projects/{project_id}/pipeline-deliveries", response_model=list[PipelineDeliveryOut])
def list_pipeline_deliveries(
    project_id: int,
    pipeline_id: int | None = Query(default=None),
    pipeline_run_id: int | None = Query(default=None),
    limit: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[PipelineDeliveryOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = _deliveries_stmt(project_id, pipeline_id, pipeline_run_id)
    rows = db.scalars(stmt.order_by(NotificationDelivery.id.desc()).limit(limit)).all()
    return [PipelineDeliveryOut.model_validate(r) for r in rows]


def _deliveries_stmt(project_id: int, pipeline_id: int | None, pipeline_run_id: int | None) -> Select[Any]:
    stmt = select(NotificationDelivery).where(
        NotificationDelivery.project_id == project_id,
        NotificationDelivery.pipeline_run_id.is_not(None),
    )
    if pipeline_run_id is not None:
        return stmt.where(NotificationDelivery.pipeline_run_id == pipeline_run_id)
    if pipeline_id is not None:
        run_ids = select(PipelineRun.id).where(PipelineRun.pipeline_id == pipeline_id, PipelineRun.project_id == project_id)
        return stmt.where(NotificationDelivery.pipeline_run_id.in_(run_ids))
    return stmt


@router.get("/projects/{project_id}/pipeline-deliveries/paged", response_model=PaginatedResponse[PipelineDeliveryOut])
def list_pipeline_deliveries_paged(
    project_id: int,
    pipeline_id: int | None = Query(default=None),
    pipeline_run_id: int | None = Query(default=None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PipelineDeliveryOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = _deliveries_stmt(project_id, pipeline_id, pipeline_run_id)
    rows, total = _paged(db, stmt, NotificationDelivery.id, page, page_size)
    items = [PipelineDeliveryOut.model_validate(r) for r in rows]
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("/projects/{project_id}/pipeline-deliveries/{delivery_id}/resend", response_model=PipelineDeliveryOut)
def resend_delivery(
    project_id: int,
    delivery_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PipelineDeliveryOut:
    rec = resend_pipeline_delivery(db, auth, project_id, delivery_id)
    return PipelineDeliveryOut.model_validate(rec)
