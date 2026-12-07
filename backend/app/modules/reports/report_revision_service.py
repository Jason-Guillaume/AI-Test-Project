"""测试报告不可变修订发布、显式安全摘要与快照序列化服务（D3）。

独立承载报告快照生成、修订切换、外部发布钩子容错与快照视图解析，
保障历史报告修订永久只读，绝不因后续人工改判而静默篡改已发布或已分享报告。
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.execution.models import Artifact, TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.reports.schemas import ReportEvidenceItem, ReportResultItem


def build_run_summary_snapshot(run: TestRun, results: list[TestResult]) -> dict[str, Any]:
    """根据真实最终 TestResult 明细重新核验执行指标，绝不将未执行/阻塞/空结果判为通过。"""
    final_rows = [item for item in results if getattr(item, "is_final", True)]
    total = len(final_rows)
    passed = sum(1 for item in final_rows if item.status == "passed")
    failed = sum(1 for item in final_rows if item.status in {"failed", "error"})
    blocked = sum(1 for item in final_rows if item.status == "blocked")
    skipped = sum(1 for item in final_rows if item.status == "skipped")
    cancelled = sum(1 for item in final_rows if item.status == "cancelled")
    unexecuted = sum(1 for item in final_rows if item.status in {"unexecuted", "pending", "not_run"})
    duration_ms = sum(item.duration_ms for item in final_rows)
    status = ExecutionService.evaluate_run_status(
        total_count=total, passed_count=passed, failed_count=failed,
        blocked_count=blocked, skipped_count=skipped, cancelled_count=cancelled, unexecuted_count=unexecuted,
    )
    executed = passed + failed + blocked
    pass_rate = round((passed / total) * 100, 2) if total > 0 else 0.0
    return {
        "status": status, "total_count": total, "executed_count": executed,
        "passed_count": passed, "failed_count": failed, "blocked_count": blocked,
        "skipped_count": skipped, "cancelled_count": cancelled, "unexecuted_count": unexecuted,
        "duration_ms": duration_ms, "pass_rate": pass_rate, "run_type": run.run_type,
    }


def build_safe_report_payload(
    run: TestRun,
    results: list[TestResult],
    *,
    revision_no: int = 1,
    amendment_reason: str = "",
    amended_at: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """构造显式安全报告摘要与不可变修订结果快照（绝不盲目复制 execution_manifest 或敏感载荷）。"""
    metrics = build_run_summary_snapshot(run, results)
    run_sum = run.summary_json if isinstance(run.summary_json, dict) else {}
    safe_summary: dict[str, Any] = {
        **metrics,
        "total": metrics["total_count"],
        "passed": metrics["passed_count"],
        "failed": metrics["failed_count"],
        "environment_id": run.environment_id,
        "revision_no": revision_no,
        "manifest_digest": str(run_sum.get("manifest_digest") or ""),
        "effective_config_version": str(run_sum.get("effective_config_version") or ""),
        "original_finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "amended_at": amended_at.isoformat() if amended_at else None,
        "amendment_reason": amendment_reason,
    }
    if run_sum.get("rerun_mode"):
        safe_summary["rerun_mode"] = str(run_sum["rerun_mode"])
        safe_summary["source_run_id"] = run_sum.get("source_run_id")

    final_rows = [r for r in results if getattr(r, "is_final", True)]
    snap_results = [
        {
            "id": r.id, "case_id": r.case_id, "case_title": r.case_title,
            "status": r.status, "duration_ms": r.duration_ms,
            "attempt_no": r.attempt_no, "is_final": True,
            "actual_result": redact_sensitive_text(r.actual_result or ""),
            "error_message": redact_sensitive_text(r.error_message or ""),
            "step_logs": redact_sensitive_data(r.step_logs or [], strict_header_mode=True),
            "metrics_json": redact_sensitive_data(r.metrics_json or {}, strict_header_mode=True),
        }
        for r in final_rows
    ]
    snapshot_payload = {
        "schema_version": "report-snapshot-v1",
        "revision_no": revision_no,
        "captured_at": datetime.now(UTC).isoformat(),
        "metrics": metrics,
        "results": snap_results,
    }
    return safe_summary, snapshot_payload


def publish_report_revision(
    db: Session,
    *,
    run: TestRun,
    report_type: str = "case_run",
    created_by: int | None = None,
    title: str | None = None,
    amendment_reason: str = "",
    amended_at: datetime | None = None,
    external_publish_hook: Callable[[Report], None] | None = None,
) -> Report:
    """在同一事务内发布不可变报告新修订：保留旧修订完整可读，原子切换 is_current 与 run.current_report_id。"""
    existing_rows = list(
        db.scalars(
            select(Report)
            .where(Report.run_id == run.id, Report.report_type == report_type, Report.deleted_at.is_(None))
            .order_by(Report.revision_no.desc(), Report.id.desc())
            .with_for_update()
        ).all()
    )
    prev_current = next((r for r in existing_rows if r.is_current), existing_rows[0] if existing_rows else None)
    next_rev = (existing_rows[0].revision_no + 1) if existing_rows else 1
    for row in existing_rows:
        if row.is_current:
            row.is_current = False
    db.flush()

    results = list(
        db.scalars(select(TestResult).where(TestResult.run_id == run.id).order_by(TestResult.id.asc())).all()
    )
    safe_summary, snap_payload = build_safe_report_payload(
        run, results, revision_no=next_rev, amendment_reason=amendment_reason, amended_at=amended_at
    )
    base_title = (title or f"测试报告：{run.name}").strip()
    rep_title = base_title if next_rev == 1 else f"{base_title}（修订 v{next_rev}）"
    rep = Report(
        project_id=run.project_id, run_id=run.id, report_type=report_type, title=rep_title,
        revision_no=next_rev, is_current=True,
        supersedes_report_id=prev_current.id if prev_current is not None else None,
        publication_status="published", amendment_reason=amendment_reason, amended_at=amended_at,
        summary_json=safe_summary, snapshot_json=snap_payload, created_by=created_by,
    )
    db.add(rep)
    db.flush()
    if external_publish_hook is not None:
        try:
            external_publish_hook(rep)
        except Exception as exc:  # noqa: BLE001
            rep.publication_status = "failed"
            rep.summary_json = {
                **rep.summary_json,
                "publication_error": redact_sensitive_text(str(exc))[:300],
            }
            db.flush()
    run.current_report_id = rep.id
    db.flush()
    return rep


def detail_from_snapshot(
    snap_results: list[dict[str, Any]], evidences: list[Artifact]
) -> tuple[list[dict[str, Any]], list[ReportResultItem], list[ReportEvidenceItem]]:
    failure_reasons = [
        {
            "result_id": item["id"], "case_title": item["case_title"], "status": item["status"],
            "error_message": item.get("error_message") or item.get("actual_result") or "未记录具体失败原因",
            "duration_ms": item.get("duration_ms", 0),
        }
        for item in snap_results
        if item.get("status") in {"failed", "error", "blocked"}
    ]
    result_items = [
        ReportResultItem(
            id=int(item["id"]), case_id=item.get("case_id"), case_title=str(item.get("case_title") or ""),
            status=str(item.get("status") or ""), duration_ms=int(item.get("duration_ms") or 0),
            actual_result=str(item.get("actual_result") or ""), error_message=str(item.get("error_message") or ""),
            step_logs=list(item.get("step_logs") or []), metrics_json=dict(item.get("metrics_json") or {}),
        )
        for item in snap_results
    ]
    evidence_items = [
        ReportEvidenceItem(
            artifact_id=art.id, kind=art.kind, name=art.name,
            content_type=art.content_type, size_bytes=art.size_bytes, result_id=art.result_id,
        )
        for art in evidences
    ]
    return failure_reasons, result_items, evidence_items
