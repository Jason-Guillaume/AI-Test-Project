"""报告中心 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.pagination import PaginatedResponse
from app.modules.reports.schemas import PublicReportCreate, PublicReportOut, ReportOut, ReportTrendPoint
from app.modules.reports.service import ReportService

router = APIRouter(tags=["reports"])


@router.get("/projects/{project_id}/reports", response_model=PaginatedResponse[ReportOut])
def list_reports(
    project_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    report_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ReportOut]:
    return ReportService.list_reports(db, auth, project_id, page=page, page_size=page_size, report_type=report_type)


@router.get("/projects/{project_id}/reports/trend", response_model=list[ReportTrendPoint])
def report_trend(
    project_id: int,
    limit: int = Query(20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ReportTrendPoint]:
    return ReportService.get_trend(db, auth, project_id, limit=limit)


@router.post("/projects/{project_id}/reports/{report_id}/share", response_model=PublicReportOut, status_code=status.HTTP_201_CREATED)
def share_report(
    project_id: int,
    report_id: int,
    body: PublicReportCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PublicReportOut:
    return ReportService.create_public_share(db, auth, project_id, report_id, body)


@router.get("/public/reports/{share_token}")
def view_public_report(share_token: str, db: Session = Depends(get_db)) -> dict:
    return ReportService.get_public_report(db, share_token)
