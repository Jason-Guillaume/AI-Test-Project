"""测试报告公开只读分享管理与软删除注册契约服务。"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestResult
from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from app.modules.reports.schemas import PublicReportCreate, PublicReportOut
from app.modules.system.service import record_audit


class ReportShareMixin:
    """公开只读报告链接创建、撤销与匿名查看能力集合。"""

    @staticmethod
    def create_public_share(
        db: Session, auth: AuthContext, project_id: int, report_id: int, body: PublicReportCreate
    ) -> PublicReportOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rep = db.scalar(
            select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
        )
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")
        pub = PublicReport(
            report_id=rep.id,
            share_token=secrets.token_urlsafe(32),
            expires_at=datetime.now(UTC) + timedelta(hours=body.expires_hours),
            created_by=auth.user_id,
        )
        db.add(pub)
        db.flush()
        record_audit(
            db,
            action="report.share.create",
            resource_type="public_report",
            resource_id=pub.id,
            summary=f"生成只读公开报告链接：{rep.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pub)
        return PublicReportOut.model_validate(pub)

    @staticmethod
    def revoke_public_share(db: Session, auth: AuthContext, project_id: int, share_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pub = db.get(PublicReport, share_id)
        if pub is None:
            raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "公开报告分享不存在")
        rep = db.get(Report, pub.report_id)
        if rep is None or rep.project_id != project_id:
            raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "公开报告分享不存在")
        pub.revoked_at = datetime.now(UTC)
        record_audit(
            db,
            action="report.share.revoke",
            resource_type="public_report",
            resource_id=pub.id,
            summary=f"撤销公开报告分享链接：{rep.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

    @staticmethod
    def get_public_report(db: Session, share_token: str) -> dict:
        pub = db.scalar(select(PublicReport).where(PublicReport.share_token == share_token))
        if pub is None or pub.revoked_at is not None:
            raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "公开报告不存在或已撤销")
        if pub.expires_at <= datetime.now(UTC):
            raise AppError(410, "PUBLIC_REPORT_EXPIRED", "公开报告已过期")
        rep = db.scalar(select(Report).where(Report.id == pub.report_id, Report.deleted_at.is_(None)))
        if rep is None:
            raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "公开报告不存在或已删除")

        pub.access_count += 1
        pub.last_accessed_at = datetime.now(UTC)
        results = []
        if rep.run_id:
            rows = db.scalars(
                select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())
            ).all()
            results = [
                {
                    "case_title": row.case_title,
                    "status": row.status,
                    "duration_ms": row.duration_ms,
                    "error_message": row.error_message,
                }
                for row in rows
            ]
        allure_versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.report_id == rep.id, AllureReportVersion.is_cleaned.is_(False))
            .order_by(AllureReportVersion.version_no.desc())
        ).all()
        db.commit()
        return {
            "title": rep.title,
            "report_type": rep.report_type,
            "summary": rep.summary_json,
            "created_at": rep.created_at,
            "results": results,
            "allure_versions": [
                {
                    "version_id": version.id,
                    "version_no": version.version_no,
                    "source_type": version.source_type,
                    "summary": version.summary_json,
                }
                for version in allure_versions
            ],
        }


class ReportSoftDeleteHandler:
    """报告模块软删除注册契约实现（供统一回收站调用）。"""

    resource_type = "report"

    def check_restore(self, db: Session, *, project_id: int, resource_id: int) -> RestoreCheckResult:
        rep = db.scalar(select(Report).where(Report.id == resource_id, Report.project_id == project_id))
        if rep is None:
            return RestoreCheckResult(can_restore=False, conflict_reason="报告记录已不存在")
        return RestoreCheckResult(can_restore=True)

    def restore(
        self, db: Session, *, project_id: int, resource_id: int, conflict_strategy: str = "reject"
    ) -> RestoreOutcome:
        rep = db.scalar(select(Report).where(Report.id == resource_id, Report.project_id == project_id))
        if rep is None:
            return RestoreOutcome(restored=False, detail="报告记录不存在")
        rep.deleted_at = None
        rep.deleted_by = None
        rep.delete_source = ""
        db.flush()
        return RestoreOutcome(restored=True)

    def check_purge(self, db: Session, *, project_id: int, resource_id: int) -> PurgeCheckResult:
        active_share = db.scalar(
            select(PublicReport.id).where(
                PublicReport.report_id == resource_id,
                PublicReport.revoked_at.is_(None),
                PublicReport.expires_at > datetime.now(UTC),
            )
        )
        if active_share is not None:
            return PurgeCheckResult(
                can_purge=False,
                blocking_reasons=["该报告仍存在有效公开分享链接，请先撤销后再永久删除"],
            )
        return PurgeCheckResult(can_purge=True)

    def purge(self, db: Session, *, project_id: int, resource_id: int) -> bool:
        rep = db.scalar(select(Report).where(Report.id == resource_id, Report.project_id == project_id))
        if rep is None:
            return False
        db.delete(rep)
        db.flush()
        return True


soft_delete_registry.register(ReportSoftDeleteHandler())
