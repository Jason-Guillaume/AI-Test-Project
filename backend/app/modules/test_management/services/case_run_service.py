"""用例直接运行服务：预览、不可变意图确认、作用域幂等、手工结果登记与原子完结。"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job, TestResult, TestRun
from app.modules.execution.schemas import ArtifactOut, TestResultOut, TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import (
    CaseRunPreviewOut,
    CaseRunSelection,
    CaseRunStart,
    ManualResultAmendRequest,
    ManualResultUpdate,
)
from app.modules.test_management.services.case_run_executor import (
    CASE_RUN_JOB_TYPE,
    finalize_case_run_atomic,
)
from app.modules.test_management.services.case_selection import build_preview_and_manifest
from app.modules.test_management.services.execution_manifest import canonical_digest, normalize_step_snapshot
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


def _pending_job(db: Session, run: TestRun) -> Job | None:
    if run.job_id is None:
        return None
    job = db.get(Job, run.job_id)
    return job if job is not None and job.status not in TERMINAL_JOB_STATUSES else None


def _scoped_idempotency_key(project_id: int, user_id: int, raw_key: str | None) -> str | None:
    if not raw_key or not raw_key.strip():
        return None
    scoped = f"case-run:p{project_id}:u{user_id}:{raw_key.strip()}"
    if len(scoped) <= 128:
        return scoped
    return f"case-run:p{project_id}:u{user_id}:{canonical_digest(raw_key.strip())[:40]}"


def _compute_intent_digest(body: CaseRunStart, manifest_digest: str) -> str:
    return canonical_digest({
        "case_ids": list(dict.fromkeys(body.case_ids)),
        "execution_set_id": body.execution_set_id,
        "environment_id": body.environment_id,
        "link_ids": sorted(set(body.link_ids)),
        "execution_mode": body.execution_mode,
        "max_concurrency": body.max_concurrency,
        "timeout_seconds": body.timeout_seconds,
        "name": body.name.strip(),
        "manifest_digest": body.preview_digest or manifest_digest,
    })


def _validate_environment_policy(manifest: dict[str, Any], body: CaseRunStart) -> None:
    auto_targets = [t for t in manifest.get("targets", []) if t.get("mode") == "auto"]
    if not auto_targets:
        return
    env_snap = manifest.get("environment") or {}
    if env_snap.get("is_production") and not body.confirm_environment:
        raise AppError(422, "PRODUCTION_ENV_CONFIRM_REQUIRED", "向生产环境发起自动测试必须显式确认（confirm_environment=true）")
    if body.environment_id is None and not body.confirm_environment:
        needs_base_url = any(
            t.get("asset_type") == "api_definition"
            and not str((t.get("asset_snapshot") or {}).get("path") or "").startswith(("http://", "https://"))
            for t in auto_targets
        )
        if needs_base_url:
            raise AppError(422, "ENVIRONMENT_REQUIRED_FOR_AUTO_RUN", "自动执行相对路径接口前必须选择目标环境或显式确认")


def _precreate_results(db: Session, run: TestRun, manifest: dict[str, Any]) -> None:
    manifest_digest = str(manifest.get("manifest_digest") or "")
    for t in manifest.get("targets", []):
        if t.get("mode") == "auto":
            continue
        mode = str(t["mode"])
        provenance = "manual" if mode == "manual" else mode
        scope = "manual_steps" if mode == "manual" else ("code_test" if mode == "evidence" else "partial_binding")
        envelope = build_evidence_envelope(
            project_id=run.project_id, run_id=run.id, case_key=str(t.get("case_key") or ""),
            case_version=t.get("case_version"), binding_id=t.get("link_id"),
            binding_version=t.get("binding_version"), asset_type=t.get("asset_type"),
            asset_id=t.get("asset_id"), asset_revision=str(t.get("asset_revision") or ""),
            coverage_role="full" if mode == "manual" else str(t.get("coverage_role") or "partial"),
            is_required=bool(t.get("is_required", False)), environment_id=run.environment_id,
            test_identity=f"{t.get('case_key')}:{mode}", provenance=provenance,
            evidence_scope=scope, manifest_digest=manifest_digest,
        )
        base_metrics: dict[str, Any] = {
            "mode": mode, "case_key": t["case_key"], "case_version": t["case_version"], "link_id": t.get("link_id"),
            "asset_type": t.get("asset_type"), "asset_id": t.get("asset_id"), "asset_revision": t.get("asset_revision"),
            "manifest_digest": manifest_digest,
        }
        if mode == "manual":
            base_metrics["step_snapshot"] = list(t.get("step_snapshot") or [])
            base_metrics["preconditions"] = str(t.get("preconditions") or "")
            base_metrics["expected_result"] = str(t.get("expected_result") or "")
        ExecutionService.add_result(
            db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="unexecuted",
            actual_result=str(t.get("reason") or ""), metrics_json=attach_evidence_envelope(base_metrics, envelope),
        )


class CaseRunService:
    """无需测试计划的用例直接运行入口。"""

    @staticmethod
    def preview(db: Session, auth: AuthContext, project_id: int, body: CaseRunSelection) -> CaseRunPreviewOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        preview, _ = build_preview_and_manifest(db, project_id, body)
        return preview

    @staticmethod
    def start(
        db: Session, auth: AuthContext, project_id: int, body: CaseRunStart, *, extra_summary: dict[str, Any] | None = None
    ) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        preview, manifest = build_preview_and_manifest(db, project_id, body)
        idem = _scoped_idempotency_key(project_id, auth.user_id, body.idempotency_key)
        intent_digest = _compute_intent_digest(body, preview.preview_digest)

        if idem:
            existing = db.scalar(select(TestRun).where(TestRun.import_idempotency_key == idem))
            if existing is not None:
                prior_digest = (existing.summary_json or {}).get("intent_digest")
                if prior_digest and prior_digest != intent_digest:
                    raise AppError(409, "IDEMPOTENCY_KEY_CONFLICT", "同一幂等键已用于不同执行意图，禁止复写，请使用新幂等键")
                return TestRunOut.model_validate(existing)

        if body.preview_digest and body.preview_digest != preview.preview_digest:
            raise AppError(
                409,
                "PREVIEW_STALE_CONFLICT",
                "所选用例、绑定、资产、执行集或环境在预览后已发生变化，请基于最新预览重新确认",
                details={"fresh_preview": preview.model_dump(mode="json")},
            )
        if preview.case_count == 0:
            raise AppError(422, "RUN_SELECTION_EMPTY", "未选择任何有效且未归档的用例")
        if preview.ambiguous_count:
            raise AppError(422, "RUN_BINDING_AMBIGUOUS", f"{preview.ambiguous_count} 条用例存在多个可执行绑定，请先在预览中选择")
        _validate_environment_policy(manifest, body)

        auto = [t for t in manifest["targets"] if t["mode"] == "auto"]
        fencing_token = uuid.uuid4().hex
        summary = {
            "case_count": preview.case_count, "manual_count": preview.manual_count, "auto_count": preview.auto_count,
            "unique_auto_target_count": preview.unique_auto_target_count, "not_runnable_count": preview.not_runnable_count,
            "execution_set_id": body.execution_set_id, "execution_set_version": preview.execution_set_version,
            "manifest_digest": preview.preview_digest, "intent_digest": intent_digest, "fencing_token": fencing_token,
            **(extra_summary or {}),
        }
        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type=RUN_TYPE, user_id=auth.user_id,
            name=body.name.strip() or f"用例运行：{preview.case_count} 条", environment_id=body.environment_id,
        )
        run.import_idempotency_key = idem
        run.summary_json = {"status": "running", **summary, "execution_manifest": manifest}
        _precreate_results(db, run, manifest)
        if auto:
            job, _ = execution_engine.submit_job(
                db, org_id=org_id, project_id=project_id, job_type=CASE_RUN_JOB_TYPE, user_id=auth.user_id,
                payload={
                    "run_id": run.id, "environment_id": body.environment_id, "execution_mode": body.execution_mode,
                    "max_concurrency": body.max_concurrency, "timeout_seconds": body.timeout_seconds,
                    "manifest_digest": preview.preview_digest, "fencing_token": fencing_token,
                    "execution_manifest": manifest, "summary": summary,
                },
                concurrency_key=f"case-run:{run.id}", is_idempotent=False, max_retries=0,
                timeout_seconds=int(body.timeout_seconds * max(len(auto), 1)) + 60, auto_dispatch=False,
            )
            run.job_id = job.id
        db.commit()
        if auto:
            execution_engine.dispatch_pending_jobs()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def record_manual_result(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultUpdate
    ) -> TestResultOut:
        require_project_role(db, auth, project_id, min_role="tester")
        run = _load_run(db, project_id, run_id, for_update=True)
        if run.finished_at is not None:
            raise AppError(409, "RUN_ALREADY_COMPLETED", "运行已完成，结果不可再修改；如需更正请发起授权修订或重跑")
        res = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id).with_for_update())
        if res is None or (res.metrics_json or {}).get("mode") != "manual":
            raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "该结果不是待登记的手工结果")
        if body.expected_version is not None and (res.version or 1) != body.expected_version:
            raise AppError(
                409,
                "MANUAL_RESULT_VERSION_CONFLICT",
                f"该手工结果已被他人更新至版本 v{res.version}，请刷新后合并提交",
            )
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
            project_id=run.project_id, run_id=run.id,
            case_key=str(existing_metrics.get("case_key") or ""),
            case_version=existing_metrics.get("case_version"),
            coverage_role="full", is_required=bool(existing_metrics.get("is_required", False)),
            environment_id=run.environment_id, test_identity=f"{existing_metrics.get('case_key') or res.case_id}:manual",
            attempt_no=res.attempt_no, is_final=res.is_final, executed_at=now_iso,
            provenance="manual", evidence_scope="manual_steps",
            manifest_digest=str(existing_metrics.get("manifest_digest") or ""),
            artifact_ids=artifact_ids,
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

    @staticmethod
    def amend_manual_result(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultAmendRequest
    ) -> TestResultOut:
        """已完成运行的授权修订：保留原结果行不可变，新增下一尝试记录并重算运行汇总。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        run = _load_run(db, project_id, run_id, for_update=True)
        if run.finished_at is None:
            raise AppError(409, "RUN_NOT_COMPLETED", "运行尚未完成，请直接编辑手工结果")
        old = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id).with_for_update())
        if old is None or (old.metrics_json or {}).get("mode") != "manual" or not old.is_final:
            raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "待修订的最终手工结果不存在")
        existing_metrics = dict(old.metrics_json or {})
        step_snapshot = existing_metrics.get("step_snapshot") or []
        final_body = body.model_copy(update={"submission_mode": "final"})
        step_logs, artifact_ids, progress = validate_manual_submission(
            db, project_id=project_id, run_id=run.id, step_snapshot=step_snapshot, body=final_body
        )
        old.is_final = False
        now_iso = datetime.now(UTC).isoformat()
        next_attempt = (old.attempt_no or 1) + 1
        envelope = build_evidence_envelope(
            project_id=run.project_id, run_id=run.id,
            case_key=str(existing_metrics.get("case_key") or ""),
            case_version=existing_metrics.get("case_version"),
            coverage_role="full", is_required=bool(existing_metrics.get("is_required", False)),
            environment_id=run.environment_id, test_identity=f"{existing_metrics.get('case_key') or old.case_id}:manual",
            attempt_no=next_attempt, is_final=True, executed_at=now_iso,
            provenance="manual", evidence_scope="manual_steps",
            manifest_digest=str(existing_metrics.get("manifest_digest") or ""),
            artifact_ids=artifact_ids,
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
                    "amended_from_result_id": old.id, "amendment_reason": body.amendment_reason.strip(),
                },
                envelope,
            ),
        )
        db.add(amended)
        db.flush()
        ExecutionService.finalize_run(db, run, summary_extra={k: v for k, v in (run.summary_json or {}).items() if k != "status"})
        record_audit(
            db, action="case_run.manual_amend", resource_type="test_result", resource_id=amended.id,
            summary=f"修订已完成运行 #{run.id} 的手工结果 #{old.id} -> #{amended.id}：{body.amendment_reason[:120]}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(amended)
        return TestResultOut.model_validate(amended)

    @staticmethod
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

    @staticmethod
    def complete(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        require_project_role(db, auth, project_id, min_role="tester")
        run = _load_run(db, project_id, run_id, for_update=True)
        if run.finished_at is not None:
            return TestRunOut.model_validate(run)
        if _pending_job(db, run) is not None:
            raise AppError(409, "RUN_AUTO_PART_RUNNING", "自动执行部分尚未结束，请稍后再完成")
        run = finalize_case_run_atomic(
            db, run.id, {k: v for k, v in (run.summary_json or {}).items() if k not in {"status", "execution_manifest"}}
        )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def rerun_failed(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        """从历史运行提取失败用例，发起新的直接运行（C6 将扩展原清单/当前版本双模式）。"""
        source = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if source is None:
            raise AppError(404, "RUN_NOT_FOUND", "源运行记录不存在")
        failed: list[Any] = list(dict.fromkeys(db.scalars(select(TestResult.case_id).where(
            TestResult.run_id == run_id, TestResult.is_final.is_(True), TestResult.case_id.is_not(None),
            TestResult.status.in_(["failed", "error", "blocked"]),
        )).all()))
        if not failed:
            raise AppError(400, "NO_FAILED_CASES_TO_RERUN", "源运行记录中没有可重跑的失败用例")
        body = CaseRunStart(case_ids=failed, environment_id=source.environment_id, name=f"失败重跑：源运行 #{run_id}")
        return CaseRunService.start(
            db, auth, project_id, body, extra_summary={"rerun_mode": "current_version", "source_run_id": run_id}
        )
