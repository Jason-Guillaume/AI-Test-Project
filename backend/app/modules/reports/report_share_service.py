"""测试报告公开只读分享管理与软删除注册契约服务。"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.execution.models import TestResult
from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)
from app.modules.reports.allure_delivery import invalidate_allure_auth_cache
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from app.modules.reports.schemas import PublicReportCreate, PublicReportListItemOut, PublicReportOut
from app.modules.system.service import record_audit


class ReportShareMixin:
    """公开只读报告链接创建、列表管理、撤销与匿名查看能力集合。"""

    @staticmethod
    def list_public_shares(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        report_id: int | None = None,
    ) -> list[PublicReportListItemOut]:
        """返回项目下全部公开报告分享链接列表（供管理与撤销）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = (
            select(PublicReport, Report)
            .join(Report, Report.id == PublicReport.report_id)
            .where(Report.project_id == project_id, Report.deleted_at.is_(None))
        )
        if report_id is not None:
            stmt = stmt.where(PublicReport.report_id == report_id)
        rows = db.execute(stmt.order_by(PublicReport.id.desc())).all()
        now = datetime.now(UTC)
        return [
            PublicReportListItemOut(
                id=pub.id,
                report_id=pub.report_id,
                share_token=pub.share_token,
                expires_at=pub.expires_at,
                revoked_at=pub.revoked_at,
                access_count=pub.access_count,
                last_accessed_at=pub.last_accessed_at,
                created_at=pub.created_at,
                report_title=rep.title,
                report_type=rep.report_type,
                is_expired=pub.expires_at <= now,
                is_revoked=pub.revoked_at is not None,
            )
            for pub, rep in rows
        ]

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
        invalidate_allure_auth_cache(share_id=pub.id, report_id=pub.report_id)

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
        snap = rep.snapshot_json if isinstance(rep.snapshot_json, dict) else {}
        if isinstance(snap.get("results"), list):
            results = [
                {
                    "case_title": str(row.get("case_title") or ""),
                    "status": str(row.get("status") or ""),
                    "duration_ms": int(row.get("duration_ms") or 0),
                    "error_message": redact_sensitive_text(str(row.get("error_message") or "")),
                }
                for row in snap["results"]
            ]
        elif rep.run_id:
            rows = db.scalars(
                select(TestResult)
                .where(TestResult.run_id == rep.run_id, TestResult.is_final.is_(True))
                .order_by(TestResult.id.asc())
            ).all()
            results = [
                {
                    "case_title": row.case_title,
                    "status": row.status,
                    "duration_ms": row.duration_ms,
                    "error_message": redact_sensitive_text(row.error_message),
                }
                for row in rows
            ]
        else:
            results = []

        raw_summary = dict(rep.summary_json or {})
        for forbidden_key in ("execution_manifest", "fencing_token", "ciphertext", "executable_snapshot"):
            raw_summary.pop(forbidden_key, None)
        safe_summary = redact_sensitive_data(raw_summary, strict_header_mode=True)

        allure_versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.report_id == rep.id, AllureReportVersion.is_cleaned.is_(False))
            .order_by(AllureReportVersion.version_no.desc())
        ).all()
        db.commit()
        return {
            "title": rep.title,
            "report_type": rep.report_type,
            "revision_no": rep.revision_no,
            "is_current": rep.is_current,
            "publication_status": rep.publication_status,
            "amendment_reason": rep.amendment_reason,
            "amended_at": rep.amended_at,
            "summary": safe_summary,
            "created_at": rep.created_at,
            "results": results,
            "allure_versions": [
                {
                    "version_id": version.id,
                    "version_no": version.version_no,
                    "source_type": version.source_type,
                    "summary": redact_sensitive_data(version.summary_json, strict_header_mode=True),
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
        invalidate_allure_auth_cache(report_id=resource_id)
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
        invalidate_allure_auth_cache(report_id=resource_id)
        return True


soft_delete_registry.register(ReportSoftDeleteHandler())
