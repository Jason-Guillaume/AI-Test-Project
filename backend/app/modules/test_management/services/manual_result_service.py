"""手工测试结果登记、已完成运行授权修订（联动发布不可变报告新修订）与受控附件服务（D3 / C2）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.schemas import ArtifactOut, TestResultOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.report_revision_service import publish_report_revision
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import ManualResultAmendRequest, ManualResultUpdate
from app.modules.test_management.services.execution_manifest import normalize_step_snapshot
from app.modules.test_management.services.manual_result_validator import validate_manual_submission

RUN_TYPE = "case_run"


def _load_run(db: Session, project_id: int, run_id: int, *, for_update: bool = False) -> TestRun:
    stmt = select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == RUN_TYPE)
    if for_update:
        stmt = stmt.with_for_update()
    run = db.scalar(stmt)
    if run is None:
        raise AppError(404, "RUN_NOT_FOUND", "用例运行记录不存在")
    return run


def record_manual_result(
    db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultUpdate
) -> TestResultOut:
    """登记或暂存运行中用例的手工执行结果（乐观锁防覆盖，草稿不计为最终通过）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    run = _load_run(db, project_id, run_id, for_update=True)
    if run.finished_at is not None:
        raise AppError(409, "RUN_ALREADY_COMPLETED", "运行已完成，结果不可再修改；如需更正请发起授权修订或重跑")
    res = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id).with_for_update())
    if res is None or (res.metrics_json or {}).get("mode") != "manual":
        raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "该结果不是待登记的手工结果")
    if body.expected_version is not None and (res.version or 1) != body.expected_version:
        raise AppError(409, "MANUAL_RESULT_VERSION_CONFLICT", f"该手工结果已被他人更新至版本 v{res.version}，请刷新后合并提交")
    existing_metrics = dict(res.metrics_json or {})
    step_snapshot = existing_metrics.get("step_snapshot")
    if step_snapshot is None:
        case = db.get(TestCase, res.case_id) if res.case_id else None
        step_snapshot = normalize_step_snapshot(case.steps if case else [])
    step_logs, artifact_ids, progress = validate_manual_submission(
        db, project_id=project_id, run_id=run.id, step_snapshot=step_snapshot, body=body
    )
    is_draft = body.submission_mode == "draft"
    res.status = "unexecuted" if is_draft else body.status
    res.actual_result = body.actual_result
    res.error_message = body.comment if (not is_draft and body.status in {"failed", "blocked"}) else ""
    res.step_logs = step_logs
    res.executed_by = auth.user_id
    res.version = (res.version or 1) + 1
    now_iso = datetime.now(UTC).isoformat()
    envelope = build_evidence_envelope(
        project_id=run.project_id, run_id=run.id, case_key=str(existing_metrics.get("case_key") or ""),
        case_version=existing_metrics.get("case_version"), coverage_role="full",
        is_required=bool(existing_metrics.get("is_required", False)), environment_id=run.environment_id,
        test_identity=f"{existing_metrics.get('case_key') or res.case_id}:manual",
        attempt_no=res.attempt_no, is_final=res.is_final, executed_at=now_iso,
        provenance="manual", evidence_scope="manual_steps",
        manifest_digest=str(existing_metrics.get("manifest_digest") or ""), artifact_ids=artifact_ids,
    )
    res.metrics_json = attach_evidence_envelope(
        {
            **existing_metrics, "step_snapshot": step_snapshot, "recorded_at": now_iso,
            "comment": body.comment, "is_draft": is_draft, "draft_status": body.status if is_draft else "",
            "step_progress": progress, "attachment_artifact_ids": artifact_ids,
        },
        envelope,
    )
    db.commit()
    db.refresh(res)
    return TestResultOut.model_validate(res)


def amend_manual_result(
    db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultAmendRequest
) -> TestResultOut:
    """已完成运行的授权修订：同事务保留原结果与旧报告只读，发布新不可变报告修订并切换当前指针。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    run = _load_run(db, project_id, run_id, for_update=True)
    if run.finished_at is None:
        raise AppError(409, "RUN_NOT_COMPLETED", "运行尚未完成，请直接编辑手工结果")
    if body.expected_run_version is not None and (run.version or 1) != body.expected_run_version:
        raise AppError(409, "RUN_VERSION_CONFLICT", f"运行记录已更新至版本 v{run.version}，请刷新后重试修订")
    old = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id).with_for_update())
    if old is None or (old.metrics_json or {}).get("mode") != "manual" or not old.is_final:
        raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "待修订的最终手工结果不存在或已被更新修订")
    if body.expected_version is not None and (old.version or 1) != body.expected_version:
        raise AppError(409, "MANUAL_RESULT_VERSION_CONFLICT", f"该结果已被并发更新至版本 v{old.version}，请刷新后重试")

    existing_metrics = dict(old.metrics_json or {})
    step_snapshot = existing_metrics.get("step_snapshot") or []
    step_logs, artifact_ids, progress = validate_manual_submission(
        db, project_id=project_id, run_id=run.id, step_snapshot=step_snapshot,
        body=body.model_copy(update={"submission_mode": "final"}),
    )
    now = datetime.now(UTC)
    now_iso, clean_reason = now.isoformat(), body.amendment_reason.strip()
    old.is_final = False
    next_attempt = (old.attempt_no or 1) + 1
    envelope = build_evidence_envelope(
        project_id=run.project_id, run_id=run.id, case_key=str(existing_metrics.get("case_key") or ""),
        case_version=existing_metrics.get("case_version"), coverage_role="full",
        is_required=bool(existing_metrics.get("is_required", False)), environment_id=run.environment_id,
        test_identity=f"{existing_metrics.get('case_key') or old.case_id}:manual",
        attempt_no=next_attempt, is_final=True, executed_at=now_iso,
        provenance="manual", evidence_scope="manual_steps",
        manifest_digest=str(existing_metrics.get("manifest_digest") or ""), artifact_ids=artifact_ids,
    )
    amended = TestResult(
        run_id=run.id, project_id=run.project_id, case_id=old.case_id, case_title=old.case_title,
        status=body.status, actual_result=body.actual_result,
        error_message=body.comment if body.status in {"failed", "blocked"} else "",
        step_logs=step_logs, attempt_no=next_attempt, is_final=True, executed_by=auth.user_id,
        metrics_json=attach_evidence_envelope(
            {
                **existing_metrics, "recorded_at": now_iso, "comment": body.comment, "is_draft": False,
                "step_progress": progress, "attachment_artifact_ids": artifact_ids,
                "amended_from_result_id": old.id, "amendment_reason": clean_reason,
            },
            envelope,
        ),
    )
    db.add(amended)
    db.flush()
    run.amended_at = now
    run.version = (run.version or 1) + 1
    ExecutionService.finalize_run(
        db, run,
        summary_extra={
            **{k: v for k, v in (run.summary_json or {}).items() if k != "status"},
            "amended_at": now_iso, "last_amendment_reason": clean_reason,
        },
        preserve_finished_at=True,
    )
    rep = publish_report_revision(
        db, run=run, report_type="case_run", created_by=auth.user_id,
        amendment_reason=clean_reason, amended_at=now,
    )
    record_audit(
        db, action="case_run.manual_amend", resource_type="test_result", resource_id=amended.id,
        summary=f"修订运行 #{run.id} 手工结果 #{old.id}->#{amended.id} 并发布报告修订 v{rep.revision_no}：{clean_reason[:120]}",
        actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
    )
    db.commit()
    db.refresh(amended)
    return TestResultOut.model_validate(amended)


def upload_manual_attachment(
    db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int,
    *, filename: str, content: bytes, content_type: str,
) -> ArtifactOut:
    """通过受控产物服务上传手工结果附件（绝不暴露原始存储路径）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    run = _load_run(db, project_id, run_id)
    if run.finished_at is not None:
        raise AppError(409, "RUN_ALREADY_COMPLETED", "运行已完成，禁止上传新附件")
    res = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id))
    if res is None or (res.metrics_json or {}).get("mode") != "manual":
        raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "手工结果不存在")
    art = ExecutionService.save_artifact(
        db, project_id=project_id, run_id=run.id, result_id=res.id, kind="attachment",
        filename=filename or "evidence.bin", content=content, content_type=content_type or "application/octet-stream",
    )
    db.commit()
    db.refresh(art)
    return ArtifactOut.model_validate(art)
