"""统一测试报告服务：聚合公共 Job/TestRun/TestResult/Artifact 协议、趋势、分享与软删除契约。"""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.models import Artifact, TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.recycle_bin.registry import (
    PurgeCheckResult,
    RestoreCheckResult,
    RestoreOutcome,
    soft_delete_registry,
)
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from app.modules.reports.schemas import (
    AllureVersionOut,
    PublicReportCreate,
    PublicReportOut,
    ReportCreateFromRunRequest,
    ReportDetailOut,
    ReportEvidenceItem,
    ReportOut,
    ReportResultItem,
    ReportTrendPoint,
)
from app.modules.system.service import record_audit

_RUN_TYPE_TO_REPORT_TYPE: dict[str, str] = {
    "manual": "manual",
    "api": "api",
    "scenario": "scenario",
    "web": "ui",
    "ui": "ui",
    "ci": "local_pipeline",
    "local_pipeline": "local_pipeline",
    "ci_import": "local_pipeline",
    "security": "security",
    "plan": "plan",
}


def build_run_summary_snapshot(run: TestRun, results: list[TestResult]) -> dict:
    """根据真实 TestResult 明细重新核验执行指标，绝不将全量未执行/全量阻塞/空结果判为通过。"""
    total = len(results)
    passed = sum(1 for r in results if r.status == "passed")
    failed = sum(1 for r in results if r.status in {"failed", "error"})
    blocked = sum(1 for r in results if r.status == "blocked")
    skipped = sum(1 for r in results if r.status == "skipped")
    cancelled = sum(1 for r in results if r.status == "cancelled")
    unexecuted = sum(1 for r in results if r.status in {"unexecuted", "pending", "not_run"})
    duration_ms = sum(r.duration_ms for r in results)
    status = ExecutionService.evaluate_run_status(
        total_count=total,
        passed_count=passed,
        failed_count=failed,
        blocked_count=blocked,
        skipped_count=skipped,
        cancelled_count=cancelled,
        unexecuted_count=unexecuted,
    )
    executed = passed + failed + blocked
    pass_rate = round((passed / total) * 100, 2) if total > 0 else 0.0
    return {
        "status": status,
        "total_count": total,
        "executed_count": executed,
        "passed_count": passed,
        "failed_count": failed,
        "blocked_count": blocked,
        "skipped_count": skipped,
        "cancelled_count": cancelled,
        "unexecuted_count": unexecuted,
        "duration_ms": duration_ms,
        "pass_rate": pass_rate,
        "run_type": run.run_type,
    }


class ReportService:
    """统一测试报告中心服务（覆盖手工/接口/业务场景/UI/本地流水线/安全测试报告）。"""

    @staticmethod
    def list_reports(
        db: Session, auth: AuthContext, project_id: int, *, page: int, page_size: int, report_type: str | None = None
    ) -> PaginatedResponse[ReportOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Report).where(Report.project_id == project_id, Report.deleted_at.is_(None))
        if report_type:
            stmt = stmt.where(Report.report_type == report_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Report.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(items=[ReportOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)

    @staticmethod
    def create_report_from_run(
        db: Session, auth: AuthContext, project_id: int, body: ReportCreateFromRunRequest
    ) -> ReportOut:
        """基于公共 TestRun/TestResult/Artifact 生成统一测试报告并重新核验真实通过结论。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        run = db.scalar(select(TestRun).where(TestRun.id == body.run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "测试运行记录不存在")
        results = db.scalars(select(TestResult).where(TestResult.run_id == run.id).order_by(TestResult.id.asc())).all()
        snapshot = build_run_summary_snapshot(run, list(results))
        report_type = body.report_type or _RUN_TYPE_TO_REPORT_TYPE.get(run.run_type, "manual")
        title = (body.title or f"{run.name} 质量报告").strip()

        rep = Report(
            project_id=project_id,
            run_id=run.id,
            report_type=report_type,
            title=title,
            summary_json=snapshot,
            created_by=auth.user_id,
        )
        db.add(rep)
        db.flush()
        record_audit(
            db,
            action="report.create",
            resource_type="report",
            resource_id=rep.id,
            summary=f"生成统一测试报告：{rep.title}（结论：{snapshot['status']}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(rep)
        return ReportOut.model_validate(rep)

    @staticmethod
    def get_report_detail(db: Session, auth: AuthContext, project_id: int, report_id: int) -> ReportDetailOut:
        """获取统一测试报告完整明细（执行统计、失败原因、真实证据与 Allure 版本）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        rep = db.scalar(
            select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
        )
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")

        results: list[TestResult] = []
        evidences: list[Artifact] = []
        run: TestRun | None = None
        if rep.run_id:
            run = db.get(TestRun, rep.run_id)
            results = list(db.scalars(select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())).all())
            evidences = list(db.scalars(select(Artifact).where(Artifact.run_id == rep.run_id).order_by(Artifact.id.asc())).all())

        if run is not None:
            metrics = build_run_summary_snapshot(run, results)
        else:
            s = rep.summary_json or {}
            total = int(s.get("total_count", 0))
            passed = int(s.get("passed_count", 0))
            failed = int(s.get("failed_count", 0))
            blocked = int(s.get("blocked_count", 0))
            skipped = int(s.get("skipped_count", 0))
            cancelled = int(s.get("cancelled_count", 0))
            unexecuted = int(s.get("unexecuted_count", 0))
            metrics = {
                "status": ExecutionService.evaluate_run_status(
                    total_count=total,
                    passed_count=passed,
                    failed_count=failed,
                    blocked_count=blocked,
                    skipped_count=skipped,
                    cancelled_count=cancelled,
                    unexecuted_count=unexecuted,
                ),
                "total_count": total,
                "executed_count": passed + failed + blocked,
                "passed_count": passed,
                "failed_count": failed,
                "blocked_count": blocked,
                "skipped_count": skipped,
                "cancelled_count": cancelled,
                "unexecuted_count": unexecuted,
                "duration_ms": int(s.get("duration_ms", 0)),
                "pass_rate": float(s.get("pass_rate", 0.0)),
            }

        failure_reasons = [
            {
                "result_id": r.id,
                "case_title": r.case_title,
                "status": r.status,
                "error_message": r.error_message or r.actual_result or "未记录具体失败原因",
                "duration_ms": r.duration_ms,
            }
            for r in results
            if r.status in {"failed", "error", "blocked"}
        ]
        allure_versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.project_id == project_id, AllureReportVersion.report_id == rep.id)
            .order_by(AllureReportVersion.version_no.desc())
        ).all()

        return ReportDetailOut(
            report=ReportOut.model_validate(rep),
            run_status=metrics["status"],
            total_count=metrics["total_count"],
            executed_count=metrics["executed_count"],
            passed_count=metrics["passed_count"],
            failed_count=metrics["failed_count"],
            blocked_count=metrics["blocked_count"],
            skipped_count=metrics["skipped_count"],
            cancelled_count=metrics["cancelled_count"],
            unexecuted_count=metrics["unexecuted_count"],
            duration_ms=metrics["duration_ms"],
            pass_rate=metrics["pass_rate"],
            failure_reasons=failure_reasons,
            results=[
                ReportResultItem(
                    id=r.id,
                    case_id=r.case_id,
                    case_title=r.case_title,
                    status=r.status,
                    duration_ms=r.duration_ms,
                    actual_result=r.actual_result,
                    error_message=r.error_message,
                    step_logs=r.step_logs or [],
                    metrics_json=r.metrics_json or {},
                )
                for r in results
            ],
            evidences=[
                ReportEvidenceItem(
                    artifact_id=a.id,
                    kind=a.kind,
                    name=a.name,
                    content_type=a.content_type,
                    size_bytes=a.size_bytes,
                    result_id=a.result_id,
                )
                for a in evidences
            ],
            allure_versions=[AllureVersionOut.model_validate(v) for v in allure_versions],
        )

    @staticmethod
    def delete_report(db: Session, auth: AuthContext, project_id: int, report_id: int, *, reason: str = "") -> None:
        """软删除测试报告并登记统一回收站。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rep = db.scalar(
            select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
        )
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")
        rep.deleted_at = datetime.now(UTC)
        rep.deleted_by = auth.user_id
        rep.delete_source = "report_center"
        RecycleBinService.record_soft_delete(
            db,
            organization_id=org_id,
            project_id=project_id,
            resource_type="report",
            resource_id=rep.id,
            resource_key=f"RPT-{rep.id}",
            resource_name=rep.title,
            deleted_by=auth.user_id,
            deleted_by_name=auth.username,
            delete_source="report_center",
            delete_reason=reason,
            snapshot_json={"report_type": rep.report_type, "run_id": rep.run_id},
        )
        record_audit(
            db,
            action="report.delete",
            resource_type="report",
            resource_id=rep.id,
            summary=f"软删除测试报告：{rep.title}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()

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
                    status=r.status,
                    pass_rate=rate,
                    total_count=r.total_count,
                    passed_count=r.passed_count,
                    failed_count=r.failed_count,
                    blocked_count=r.blocked_count,
                    skipped_count=r.skipped_count,
                    cancelled_count=r.cancelled_count,
                    duration_ms=r.duration_ms,
                    created_at=r.created_at,
                )
            )
        return points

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
            rows = db.scalars(select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())).all()
            results = [
                {
                    "case_title": r.case_title,
                    "status": r.status,
                    "duration_ms": r.duration_ms,
                    "error_message": r.error_message,
                }
                for r in rows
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
                    "version_id": v.id,
                    "version_no": v.version_no,
                    "source_type": v.source_type,
                    "summary": v.summary_json,
                }
                for v in allure_versions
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
