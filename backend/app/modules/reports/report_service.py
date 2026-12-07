"""统一测试报告服务：列表查询、详情聚合、发布重试与趋势统计（修订发布由 report_revision_service 承载）。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.execution.models import Artifact, TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.reports.allure_delivery import invalidate_allure_auth_cache
from app.modules.reports.models import AllureReportVersion, Report
from app.modules.reports.report_revision_service import (
    build_run_summary_snapshot,
    build_safe_report_payload,
    detail_from_snapshot,
    publish_report_revision,
)
from app.modules.reports.report_share_service import ReportShareMixin, ReportSoftDeleteHandler
from app.modules.reports.schemas import (
    AllureVersionOut,
    ReportCreateFromRunRequest,
    ReportDetailOut,
    ReportEvidenceItem,
    ReportOut,
    ReportResultItem,
    ReportTrendPoint,
)
from app.modules.system.service import record_audit

__all__ = [
    "ReportService",
    "ReportSoftDeleteHandler",
    "build_run_summary_snapshot",
    "build_safe_report_payload",
    "publish_report_revision",
]

_RUN_TYPE_TO_REPORT_TYPE: dict[str, str] = {
    "manual": "manual", "api": "api", "scenario": "scenario", "web": "ui", "ui": "ui",
    "ci": "local_pipeline", "local_pipeline": "local_pipeline", "ci_import": "local_pipeline",
    "security": "security", "plan": "plan", "case_run": "case_run",
}


def _build_fallback_metrics(summary_json: dict | None) -> dict[str, Any]:
    summary = summary_json or {}
    total = int(summary.get("total_count", 0))
    passed = int(summary.get("passed_count", 0))
    failed = int(summary.get("failed_count", 0))
    blocked = int(summary.get("blocked_count", 0))
    skipped = int(summary.get("skipped_count", 0))
    cancelled = int(summary.get("cancelled_count", 0))
    unexecuted = int(summary.get("unexecuted_count", 0))
    return {
        "status": ExecutionService.evaluate_run_status(
            total_count=total, passed_count=passed, failed_count=failed,
            blocked_count=blocked, skipped_count=skipped, cancelled_count=cancelled, unexecuted_count=unexecuted,
        ),
        "total_count": total, "executed_count": passed + failed + blocked,
        "passed_count": passed, "failed_count": failed, "blocked_count": blocked,
        "skipped_count": skipped, "cancelled_count": cancelled, "unexecuted_count": unexecuted,
        "duration_ms": int(summary.get("duration_ms", 0)), "pass_rate": float(summary.get("pass_rate", 0.0)),
    }


def _build_detail_collections(
    results: list[TestResult], evidences: list[Artifact]
) -> tuple[list[dict[str, Any]], list[ReportResultItem], list[ReportEvidenceItem]]:
    final_rows = [r for r in results if getattr(r, "is_final", True)]
    failure_reasons = [
        {
            "result_id": item.id, "case_title": item.case_title, "status": item.status,
            "error_message": redact_sensitive_text(item.error_message or item.actual_result or "未记录具体失败原因"),
            "duration_ms": item.duration_ms,
        }
        for item in final_rows
        if item.status in {"failed", "error", "blocked"}
    ]
    result_items = [
        ReportResultItem(
            id=item.id, case_id=item.case_id, case_title=item.case_title, status=item.status,
            duration_ms=item.duration_ms, actual_result=redact_sensitive_text(item.actual_result),
            error_message=redact_sensitive_text(item.error_message),
            step_logs=redact_sensitive_data(item.step_logs or [], strict_header_mode=True),
            metrics_json=redact_sensitive_data(item.metrics_json or {}, strict_header_mode=True),
        )
        for item in final_rows
    ]
    evidence_items = [
        ReportEvidenceItem(
            artifact_id=art.id, kind=art.kind, name=art.name,
            content_type=art.content_type, size_bytes=art.size_bytes, result_id=art.result_id,
        )
        for art in evidences
    ]
    return failure_reasons, result_items, evidence_items


class ReportService(ReportShareMixin):
    """统一测试报告中心服务（支持不可变修订历史、安全摘要与发布失败幂等重试）。"""

    @staticmethod
    def list_reports(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        page: int,
        page_size: int,
        report_type: str | None = None,
        current_only: bool = False,
    ) -> PaginatedResponse[ReportOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Report).where(Report.project_id == project_id, Report.deleted_at.is_(None))
        if report_type:
            stmt = stmt.where(Report.report_type == report_type)
        if current_only:
            stmt = stmt.where(Report.is_current.is_(True))
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(Report.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(
            items=[ReportOut.model_validate(row) for row in rows],
            total=total, page=page, page_size=page_size,
        )

    @staticmethod
    def create_report_from_run(
        db: Session, auth: AuthContext, project_id: int, body: ReportCreateFromRunRequest
    ) -> ReportOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        run = db.scalar(select(TestRun).where(TestRun.id == body.run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "测试运行记录不存在")
        report_type = body.report_type or _RUN_TYPE_TO_REPORT_TYPE.get(run.run_type, "manual")
        title = (body.title or f"{run.name} 质量报告").strip()
        rep = publish_report_revision(
            db, run=run, report_type=report_type, created_by=auth.user_id, title=title
        )
        record_audit(
            db, action="report.create", resource_type="report", resource_id=rep.id,
            summary=f"生成统一测试报告：{rep.title}（修订 v{rep.revision_no}，结论：{rep.summary_json.get('status')}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        invalidate_allure_auth_cache(report_id=rep.id)
        db.refresh(rep)
        return ReportOut.model_validate(rep)

    @staticmethod
    def retry_publish_report(db: Session, auth: AuthContext, project_id: int, report_id: int) -> ReportOut:
        """安全重试处于 pending/failed 状态的报告发布，不重跑测试、不产生重复修订。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        rep = db.scalar(
            select(Report)
            .where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
            .with_for_update()
        )
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")
        if rep.publication_status == "published":
            return ReportOut.model_validate(rep)
        if rep.run_id:
            run = db.get(TestRun, rep.run_id)
            if run is not None:
                results = list(
                    db.scalars(select(TestResult).where(TestResult.run_id == run.id).order_by(TestResult.id.asc())).all()
                )
                safe_summary, snap_payload = build_safe_report_payload(
                    run, results, revision_no=rep.revision_no,
                    amendment_reason=rep.amendment_reason, amended_at=rep.amended_at,
                )
                rep.summary_json = safe_summary
                rep.snapshot_json = snap_payload
        rep.publication_status = "published"
        record_audit(
            db, action="report.retry_publish", resource_type="report", resource_id=rep.id,
            summary=f"重试发布测试报告 #{rep.id}（修订 v{rep.revision_no}）成功",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(rep)
        return ReportOut.model_validate(rep)

    @staticmethod
    def get_report_detail(db: Session, auth: AuthContext, project_id: int, report_id: int) -> ReportDetailOut:
        """获取报告不可变修订明细（历史修订读取自身冻结快照，不被后续修订篡改）。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        rep = db.scalar(
            select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
        )
        if rep is None:
            raise AppError(404, "REPORT_NOT_FOUND", "报告不存在")

        run: TestRun | None = db.get(TestRun, rep.run_id) if rep.run_id else None
        evidences = (
            list(db.scalars(select(Artifact).where(Artifact.run_id == rep.run_id).order_by(Artifact.id.asc())).all())
            if rep.run_id
            else []
        )
        snap = rep.snapshot_json if isinstance(rep.snapshot_json, dict) else {}
        if isinstance(snap.get("metrics"), dict) and isinstance(snap.get("results"), list):
            metrics = snap["metrics"]
            failure_reasons, result_items, evidence_items = detail_from_snapshot(snap["results"], evidences)
        else:
            results = (
                list(db.scalars(select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())).all())
                if rep.run_id
                else []
            )
            metrics = build_run_summary_snapshot(run, results) if run is not None else _build_fallback_metrics(rep.summary_json)
            failure_reasons, result_items, evidence_items = _build_detail_collections(results, evidences)

        current_rep_id = rep.id if rep.is_current else (run.current_report_id if run is not None else None)
        allure_versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.project_id == project_id, AllureReportVersion.report_id == rep.id)
            .order_by(AllureReportVersion.version_no.desc())
        ).all()
        return ReportDetailOut(
            report=ReportOut.model_validate(rep), run_status=metrics["status"],
            revision_no=rep.revision_no, is_current=rep.is_current,
            supersedes_report_id=rep.supersedes_report_id, current_report_id=current_rep_id,
            publication_status=rep.publication_status, amendment_reason=rep.amendment_reason,
            original_finished_at=run.finished_at if run is not None else None, amended_at=rep.amended_at,
            total_count=metrics["total_count"], executed_count=metrics["executed_count"],
            passed_count=metrics["passed_count"], failed_count=metrics["failed_count"],
            blocked_count=metrics["blocked_count"], skipped_count=metrics["skipped_count"],
            cancelled_count=metrics["cancelled_count"], unexecuted_count=metrics["unexecuted_count"],
            duration_ms=metrics["duration_ms"], pass_rate=metrics["pass_rate"],
            failure_reasons=failure_reasons, results=result_items, evidences=evidence_items,
            allure_versions=[AllureVersionOut.model_validate(version) for version in allure_versions],
        )

    @staticmethod
    def delete_report(db: Session, auth: AuthContext, project_id: int, report_id: int, *, reason: str = "") -> None:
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
            db, organization_id=org_id, project_id=project_id, resource_type="report",
            resource_id=rep.id, resource_key=f"RPT-{rep.id}", resource_name=rep.title,
            deleted_by=auth.user_id, deleted_by_name=auth.username, delete_source="report_center",
            delete_reason=reason, snapshot_json={"report_type": rep.report_type, "run_id": rep.run_id},
        )
        record_audit(
            db, action="report.delete", resource_type="report", resource_id=rep.id,
            summary=f"软删除测试报告：{rep.title}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        invalidate_allure_auth_cache(report_id=rep.id)

    @staticmethod
    def get_trend(db: Session, auth: AuthContext, project_id: int, limit: int = 20) -> list[ReportTrendPoint]:
        require_project_role(db, auth, project_id, min_role="viewer")
        runs = db.scalars(
            select(TestRun).where(TestRun.project_id == project_id).order_by(TestRun.id.desc()).limit(limit)
        ).all()
        return [
            ReportTrendPoint(
                run_id=run.id, name=run.name, run_type=run.run_type, status=run.status,
                pass_rate=float((run.summary_json or {}).get("pass_rate", 0.0)),
                total_count=run.total_count, passed_count=run.passed_count, failed_count=run.failed_count,
                blocked_count=run.blocked_count, skipped_count=run.skipped_count, cancelled_count=run.cancelled_count,
                duration_ms=run.duration_ms, created_at=run.created_at,
            )
            for run in reversed(runs)
        ]
