"""报告中心、趋势统计与公开只读报告服务（复用 TestJam public_reports 语义）。"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.models import TestResult, TestRun
from app.modules.reports.models import PublicReport, Report
from app.modules.reports.schemas import PublicReportCreate, PublicReportOut, ReportOut, ReportTrendPoint


class ReportService:
    """统一报告中心服务（测试计划/API/UI/CI/安全/AI 评测入口）。"""

    @staticmethod
    def list_reports(
        db: Session, auth: AuthContext, project_id: int, *, page: int, page_size: int, report_type: str | None = None
    ) -> PaginatedResponse[ReportOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Report).where(Report.project_id == project_id)
        if report_type:
            stmt = stmt.where(Report.report_type == report_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Report.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[ReportOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def get_trend(db: Session, auth: AuthContext, project_id: int, limit: int = 20) -> list[ReportTrendPoint]:
        require_project_role(db, auth, project_id, min_role="viewer")
        runs = db.scalars(
            select(TestRun).where(TestRun.project_id == project_id).order_by(TestRun.id.desc()).limit(limit)
        ).all()
        points = []
        for r in reversed(runs):
            rate = float((r.summary_json or {}).get("pass_rate", 0.0))
            points.append(
                ReportTrendPoint(
                    run_id=r.id,
                    name=r.name,
                    run_type=r.run_type,
                    pass_rate=rate,
                    total_count=r.total_count,
                    failed_count=r.failed_count,
                    created_at=r.created_at,
                )
            )
        return points

    @staticmethod
    def create_public_share(db: Session, auth: AuthContext, project_id: int, report_id: int, body: PublicReportCreate) -> PublicReportOut:
        require_project_role(db, auth, project_id, min_role="tester")
        rep = db.scalar(select(Report).where(Report.id == report_id, Report.project_id == project_id))
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")
        pub = PublicReport(
            report_id=rep.id,
            share_token=secrets.token_urlsafe(32),
            expires_at=datetime.now(UTC) + timedelta(hours=body.expires_hours),
            created_by=auth.user_id,
        )
        db.add(pub)
        db.commit()
        db.refresh(pub)
        return PublicReportOut.model_validate(pub)

    @staticmethod
    def get_public_report(db: Session, share_token: str) -> dict:
        pub = db.scalar(select(PublicReport).where(PublicReport.share_token == share_token))
        if pub is None or pub.revoked_at is not None:
            raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "公开报告不存在或已撤销")
        if pub.expires_at <= datetime.now(UTC):
            raise AppError(410, "PUBLIC_REPORT_EXPIRED", "公开报告已过期")
        rep = db.get(Report, pub.report_id)
        assert rep is not None
        results = []
        if rep.run_id:
            rows = db.scalars(select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())).all()
            results = [{"case_title": r.case_title, "status": r.status, "duration_ms": r.duration_ms, "error_message": r.error_message} for r in rows]
        return {
            "title": rep.title,
            "report_type": rep.report_type,
            "summary": rep.summary_json,
            "created_at": rep.created_at,
            "results": results,
        }
