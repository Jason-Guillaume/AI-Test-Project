"""统一测试报告服务：查询、详情聚合与趋势统计（公开分享与软删除契约由 report_share_service 承载并在此兼容导出）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.execution.models import Artifact, TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.recycle_bin.recycle_service import RecycleBinService
from app.modules.reports.allure_delivery import invalidate_allure_auth_cache
from app.modules.reports.models import AllureReportVersion, Report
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

__all__ = ["ReportService", "ReportSoftDeleteHandler", "build_run_summary_snapshot"]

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
    "case_run": "case_run",
}


def build_run_summary_snapshot(run: TestRun, results: list[TestResult]) -> dict:
    """根据真实 TestResult 明细重新核验执行指标，绝不将全量未执行/全量阻塞/空结果判为通过；重试尝试只计最终结论。"""
    results = [item for item in results if getattr(item, "is_final", True)]
    total = len(results)
    passed = sum(1 for item in results if item.status == "passed")
    failed = sum(1 for item in results if item.status in {"failed", "error"})
    blocked = sum(1 for item in results if item.status == "blocked")
    skipped = sum(1 for item in results if item.status == "skipped")
    cancelled = sum(1 for item in results if item.status == "cancelled")
    unexecuted = sum(1 for item in results if item.status in {"unexecuted", "pending", "not_run"})
    duration_ms = sum(item.duration_ms for item in results)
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


def _build_fallback_metrics(summary_json: dict | None) -> dict:
    """当报告未关联 TestRun 时，从已持久化摘要重新核验真实运行状态指标。"""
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
        "duration_ms": int(summary.get("duration_ms", 0)),
        "pass_rate": float(summary.get("pass_rate", 0.0)),
    }


def _build_detail_collections(
    results: list[TestResult], evidences: list[Artifact]
) -> tuple[list[dict], list[ReportResultItem], list[ReportEvidenceItem]]:
    """构建报告详情的失败原因列表、用例结果明细与真实证据列表。"""
    failure_reasons = [
        {
            "result_id": item.id,
            "case_title": item.case_title,
            "status": item.status,
            "error_message": item.error_message or item.actual_result or "未记录具体失败原因",
            "duration_ms": item.duration_ms,
        }
        for item in results
        if item.status in {"failed", "error", "blocked"}
    ]
    result_items = [
        ReportResultItem(
            id=item.id,
            case_id=item.case_id,
            case_title=item.case_title,
            status=item.status,
            duration_ms=item.duration_ms,
            actual_result=item.actual_result,
            error_message=item.error_message,
            step_logs=item.step_logs or [],
            metrics_json=item.metrics_json or {},
        )
        for item in results
    ]
    evidence_items = [
        ReportEvidenceItem(
            artifact_id=art.id,
            kind=art.kind,
            name=art.name,
            content_type=art.content_type,
            size_bytes=art.size_bytes,
            result_id=art.result_id,
        )
        for art in evidences
    ]
    return failure_reasons, result_items, evidence_items


class ReportService(ReportShareMixin):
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
        return PaginatedResponse(
            items=[ReportOut.model_validate(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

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
        invalidate_allure_auth_cache(report_id=rep.id)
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
            results = list(
                db.scalars(select(TestResult).where(TestResult.run_id == rep.run_id).order_by(TestResult.id.asc())).all()
            )
            evidences = list(
                db.scalars(select(Artifact).where(Artifact.run_id == rep.run_id).order_by(Artifact.id.asc())).all()
            )

        metrics = build_run_summary_snapshot(run, results) if run is not None else _build_fallback_metrics(rep.summary_json)
        failure_reasons, result_items, evidence_items = _build_detail_collections(results, evidences)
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
            results=result_items,
            evidences=evidence_items,
            allure_versions=[AllureVersionOut.model_validate(version) for version in allure_versions],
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
        invalidate_allure_auth_cache(report_id=rep.id)

    @staticmethod
    def get_trend(db: Session, auth: AuthContext, project_id: int, limit: int = 20) -> list[ReportTrendPoint]:
        require_project_role(db, auth, project_id, min_role="viewer")
        runs = db.scalars(
            select(TestRun).where(TestRun.project_id == project_id).order_by(TestRun.id.desc()).limit(limit)
        ).all()
        points = []
        for run in reversed(runs):
            rate = float((run.summary_json or {}).get("pass_rate", 0.0))
            points.append(
                ReportTrendPoint(
                    run_id=run.id,
                    name=run.name,
                    run_type=run.run_type,
                    status=run.status,
                    pass_rate=rate,
                    total_count=run.total_count,
                    passed_count=run.passed_count,
                    failed_count=run.failed_count,
                    blocked_count=run.blocked_count,
                    skipped_count=run.skipped_count,
                    cancelled_count=run.cancelled_count,
                    duration_ms=run.duration_ms,
                    created_at=run.created_at,
                )
            )
        return points
