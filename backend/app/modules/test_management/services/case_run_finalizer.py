"""用例运行原子收尾、指标信封构造、围栏拦截落库与取消落库辅助服务（D1 / D3 / D4）。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import SessionLocal
from app.core.redaction import redact_sensitive_text
from app.modules.execution.engine_context import ExecutionContext
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.reports.report_revision_service import build_safe_report_payload


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def build_target_metrics(
    t: dict[str, Any], *, project_id: int, run_id: int, environment_id: int | None, **extra: Any
) -> dict[str, Any]:
    """为直接自动执行结果组装标准 evidence-v1 信封与观测元数据。"""
    role = str(t.get("coverage_role") or "full")
    is_req = bool(t.get("is_required", False))
    asset_type = t.get("asset_type")
    provenance = "direct_scenario" if asset_type == "scenario" else "direct_api"
    scope = "full_case" if role == "full" else "partial_binding"
    envelope = build_evidence_envelope(
        project_id=project_id, run_id=run_id, case_key=str(t.get("case_key") or ""),
        case_version=t.get("case_version"), binding_id=t.get("link_id"),
        binding_version=t.get("binding_version"), asset_type=asset_type,
        asset_id=t.get("asset_id"), asset_revision=str(t.get("asset_revision") or ""),
        coverage_role=role, is_required=is_req, environment_id=environment_id,
        test_identity=f"{asset_type}:{t.get('asset_id')}:{t.get('case_key') or t.get('case_id')}",
        provenance=provenance, evidence_scope=scope,
        manifest_digest=str(extra.get("manifest_digest") or ""),
    )
    return attach_evidence_envelope(
        {
            "mode": "auto", "case_key": t["case_key"], "case_version": t["case_version"], "link_id": t["link_id"],
            "asset_type": t["asset_type"], "asset_id": t["asset_id"], "asset_revision": t["asset_revision"],
            "group_id": t.get("group_id", ""), "shared_execution_policy": t.get("shared_execution_policy", "isolated"),
            **extra,
        },
        envelope,
    )


def record_blocked_targets(
    run_id: int,
    project_id: int,
    targets: list[dict[str, Any]],
    *,
    ctx: ExecutionContext,
    reason: str,
    manifest_digest: str,
    intended_cfg: str,
    observed: dict[str, Any] | None = None,
) -> None:
    """在围栏拦截时将目标组记录为未发起外部请求的受控阻断结果。"""
    started = now_iso()
    with SessionLocal() as db:
        if not ctx.verify_ownership(db):
            return
        run = db.get(TestRun, run_id)
        if run is None:
            return
        for t in targets:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="error",
                actual_result="未发起外部请求", error_message=redact_sensitive_text(reason),
                metrics_json=build_target_metrics(
                    t, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                    started_at=started, finished_at=now_iso(), fenced_blocked=True, block_reason=reason,
                    intended_config_version=intended_cfg, manifest_digest=manifest_digest,
                    job_id=ctx.job_id, **(observed or {}),
                ),
            )
        db.commit()


def record_cancelled_group(
    ctx: ExecutionContext, run_id: int, group: list[dict[str, Any]], manifest_digest: str
) -> None:
    with SessionLocal() as db:
        if not ctx.verify_ownership(db):
            return
        run = db.get(TestRun, run_id)
        if run is None:
            return
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="cancelled",
                actual_result="运行已取消，未执行",
                metrics_json=build_target_metrics(
                    t, project_id=run.project_id, run_id=run_id, environment_id=run.environment_id,
                    manifest_digest=manifest_digest,
                ),
            )
        db.commit()


def finalize_case_run_atomic(db: Any, run_id: int, summary_extra: dict[str, Any]) -> TestRun:
    """行锁串行化 + 幂等终态收尾（保障最多生成 1 份修订 v1 报告并写入显式安全摘要与不可变结果快照）。"""
    run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
    if run is None:
        raise ValueError(f"TestRun #{run_id} 不存在")
    if run.finished_at is not None:
        return run
    preserved = {
        k: v for k, v in (run.summary_json or {}).items()
        if k in {
            "execution_manifest", "manifest_digest", "effective_config_version",
            "intent_digest", "snapshot_id", "rerun_mode", "source_run_id",
        }
    }
    ExecutionService.finalize_run(db, run, summary_extra={**preserved, **summary_extra})
    run.version = (run.version or 1) + 1
    existing_rep = db.scalar(
        select(Report).where(
            Report.run_id == run.id, Report.report_type == "case_run",
            Report.deleted_at.is_(None), Report.is_current.is_(True),
        )
    )
    if existing_rep is None:
        results = list(
            db.scalars(select(TestResult).where(TestResult.run_id == run.id).order_by(TestResult.id.asc())).all()
        )
        safe_summary, snap_payload = build_safe_report_payload(run, results, revision_no=1)
        try:
            with db.begin_nested():
                rep = Report(
                    project_id=run.project_id, run_id=run.id, report_type="case_run",
                    title=f"测试报告：{run.name}", revision_no=1, is_current=True,
                    publication_status="published", summary_json=safe_summary,
                    snapshot_json=snap_payload, created_by=run.triggered_by,
                )
                db.add(rep)
                db.flush()
                run.current_report_id = rep.id
        except IntegrityError:
            existing_rep = db.scalar(
                select(Report).where(
                    Report.run_id == run.id, Report.report_type == "case_run",
                    Report.deleted_at.is_(None), Report.is_current.is_(True),
                )
            )
            if existing_rep is not None:
                run.current_report_id = existing_rep.id
    elif run.current_report_id is None:
        run.current_report_id = existing_rep.id
    return run


def finish_run_if_complete(ctx: ExecutionContext, run_id: int, summary_extra: dict[str, Any]) -> str:
    """自动部分完成后：复检所有权并加行锁检查是否仍有待登记手工结果，仅当无待登记项时原子收尾。"""
    with SessionLocal() as db:
        if not ctx.verify_ownership(db):
            return "stale_rejected"
        run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
        if run is None:
            return "failed"
        if run.finished_at is not None:
            return run.status
        pending = db.scalar(select(TestResult.id).where(
            TestResult.run_id == run_id, TestResult.status == "unexecuted", TestResult.metrics_json["mode"].astext == "manual"
        ).limit(1))
        if pending is None:
            finalize_case_run_atomic(db, run_id, summary_extra)
        db.commit()
        return run.status
