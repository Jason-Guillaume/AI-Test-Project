"""用例直接运行服务：预览、强制摘要确认、数据库原子幂等、加密快照隔离与原子完结（手工登记委托 manual_result_service）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job, TestRun
from app.modules.execution.schemas import ArtifactOut, TestResultOut, TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.execution.snapshot_service import create_execution_snapshot, inventory_legacy_manifests
from app.modules.test_management.schemas.execution import (
    CaseRunPreviewOut,
    CaseRunRerunRequest,
    CaseRunSelection,
    CaseRunStart,
    ManualResultAmendRequest,
    ManualResultUpdate,
)
from app.modules.test_management.services.case_run_executor import (
    CASE_RUN_JOB_TYPE,
    finalize_case_run_atomic,
)
from app.modules.test_management.services.case_run_rerun import rerun_failed_cases
from app.modules.test_management.services.case_selection import build_preview_and_manifest
from app.modules.test_management.services.execution_manifest import canonical_digest
from app.modules.test_management.services.manual_result_service import (
    amend_manual_result as _amend_manual_result,
)
from app.modules.test_management.services.manual_result_service import (
    record_manual_result as _record_manual_result,
)
from app.modules.test_management.services.manual_result_service import (
    upload_manual_attachment as _upload_manual_attachment,
)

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


def _scoped_idempotency_key(project_id: int, user_id: int, raw_key: str | None, *, scope: str = "start") -> str | None:
    if not raw_key or not raw_key.strip():
        return None
    scoped = f"case-run:{scope}:p{project_id}:u{user_id}:{raw_key.strip()}"
    if len(scoped) <= 128:
        return scoped
    return f"case-run:{scope}:p{project_id}:u{user_id}:{canonical_digest(raw_key.strip())[:40]}"


def _compute_intent_digest(body: CaseRunStart, manifest_digest: str) -> str:
    confirmed_digest = (body.preview_digest or body.approved_intent_digest or manifest_digest).strip()
    return canonical_digest({
        "case_ids": list(dict.fromkeys(body.case_ids)), "execution_set_id": body.execution_set_id,
        "environment_id": body.environment_id, "link_ids": sorted(set(body.link_ids)),
        "execution_mode": body.execution_mode, "max_concurrency": body.max_concurrency,
        "timeout_seconds": body.timeout_seconds, "confirm_environment": bool(body.confirm_environment),
        "name": body.name.strip(), "manifest_digest": confirmed_digest,
    })


def _check_existing_idempotent_run(db: Session, idem: str, intent_digest: str) -> TestRunOut | None:
    existing = db.scalar(select(TestRun).where(TestRun.import_idempotency_key == idem))
    if existing is None:
        return None
    prior_digest = existing.intent_digest or (existing.summary_json or {}).get("intent_digest")
    if prior_digest and prior_digest != intent_digest:
        raise AppError(409, "IDEMPOTENCY_KEY_CONFLICT", "同一幂等键已用于不同执行意图，禁止复写，请使用新幂等键")
    return TestRunOut.model_validate(existing)


def _validate_start_preconditions(
    preview: CaseRunPreviewOut, manifest: dict[str, Any], body: CaseRunStart
) -> None:
    if preview.case_count == 0:
        raise AppError(422, "RUN_SELECTION_EMPTY", "未选择任何有效且未归档的用例")
    if preview.ambiguous_count:
        raise AppError(422, "RUN_BINDING_AMBIGUOUS", f"{preview.ambiguous_count} 条用例存在多个可执行绑定，请先在预览中选择")

    supplied_digest = (body.preview_digest or body.approved_intent_digest or "").strip()
    auto_targets = [t for t in manifest.get("targets", []) if t.get("mode") == "auto"]
    if auto_targets and not supplied_digest:
        raise AppError(
            422, "PREVIEW_DIGEST_REQUIRED",
            "自动执行必须先预览并携带有效 preview_digest（或经授权的 approved_intent_digest）确认后启动，禁止跳过确认",
            details={"fresh_preview": preview.model_dump(mode="json")},
        )
    if supplied_digest and supplied_digest != preview.preview_digest:
        raise AppError(
            409, "PREVIEW_STALE_CONFLICT",
            "所选用例、绑定、资产、执行集或环境在预览后已发生变化，请基于最新预览重新确认",
            details={"fresh_preview": preview.model_dump(mode="json")},
        )
    if manifest.get("missing_credentials"):
        raise AppError(
            422, "CREDENTIAL_UNAVAILABLE",
            f"引用的项目凭据不存在、已吊销或无权访问：{', '.join(manifest['missing_credentials'][:5])}",
        )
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


def _persist_run_and_snapshot(
    db: Session, *, org_id: int, project_id: int, user_id: int, body: CaseRunStart,
    preview: CaseRunPreviewOut, manifest: dict[str, Any], executable_snapshot: dict[str, Any],
    idem: str | None, intent_digest: str, extra_summary: dict[str, Any] | None,
) -> tuple[TestRun, bool]:
    auto = [t for t in manifest["targets"] if t["mode"] == "auto"]
    eff_cfg = str(manifest.get("effective_config_version") or "")
    summary = {
        "case_count": preview.case_count, "manual_count": preview.manual_count, "auto_count": preview.auto_count,
        "unique_auto_target_count": preview.unique_auto_target_count, "not_runnable_count": preview.not_runnable_count,
        "execution_set_id": body.execution_set_id, "execution_set_version": preview.execution_set_version,
        "manifest_digest": preview.preview_digest, "effective_config_version": eff_cfg,
        "intent_digest": intent_digest, **(extra_summary or {}),
    }
    try:
        with db.begin_nested():
            run = ExecutionService.create_run(
                db, org_id=org_id, project_id=project_id, run_type=RUN_TYPE, user_id=user_id,
                name=body.name.strip() or f"用例运行：{preview.case_count} 条", environment_id=body.environment_id,
            )
            run.import_idempotency_key = idem
            run.intent_digest = intent_digest
            run.summary_json = {"status": "running", **summary, "execution_manifest": manifest}
            db.flush()
    except IntegrityError:
        if idem:
            reused = _check_existing_idempotent_run(db, idem, intent_digest)
            if reused is not None:
                existing = db.get(TestRun, reused.id)
                assert existing is not None
                return existing, True
        raise

    _precreate_results(db, run, manifest)
    if auto:
        snap = create_execution_snapshot(
            db, org_id=org_id, project_id=project_id, run_id=run.id, job_id=None,
            purpose="case_run_execution", effective_config_version=eff_cfg,
            manifest_digest=preview.preview_digest, executable_payload=executable_snapshot,
            credential_refs=list(manifest.get("credential_refs") or []), created_by=user_id,
        )
        run.summary_json = {**run.summary_json, "snapshot_id": snap.id}
        job, _ = execution_engine.submit_job(
            db, org_id=org_id, project_id=project_id, job_type=CASE_RUN_JOB_TYPE, user_id=user_id,
            payload={
                "run_id": run.id, "snapshot_id": snap.id, "environment_id": body.environment_id,
                "execution_mode": body.execution_mode, "max_concurrency": body.max_concurrency,
                "timeout_seconds": body.timeout_seconds, "manifest_digest": preview.preview_digest,
                "effective_config_version": eff_cfg, "execution_manifest": manifest, "summary": summary,
            },
            concurrency_key=f"case-run:{run.id}", is_idempotent=False, max_retries=0,
            timeout_seconds=int(body.timeout_seconds * max(len(auto), 1)) + 60, auto_dispatch=False,
        )
        snap.job_id = job.id
        run.job_id = job.id
    return run, False


class CaseRunService:
    """无需测试计划的用例直接运行入口。"""

    @staticmethod
    def preview(db: Session, auth: AuthContext, project_id: int, body: CaseRunSelection) -> CaseRunPreviewOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        preview, _, _ = build_preview_and_manifest(db, project_id, body)
        return preview

    @staticmethod
    def start(
        db: Session, auth: AuthContext, project_id: int, body: CaseRunStart, *, extra_summary: dict[str, Any] | None = None
    ) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        idem = _scoped_idempotency_key(project_id, auth.user_id, body.idempotency_key, scope="start")
        preview, manifest, executable_snapshot = build_preview_and_manifest(db, project_id, body)
        intent_digest = _compute_intent_digest(body, preview.preview_digest)
        if idem:
            reused = _check_existing_idempotent_run(db, idem, intent_digest)
            if reused is not None:
                return reused

        _validate_start_preconditions(preview, manifest, body)
        run, deduplicated = _persist_run_and_snapshot(
            db, org_id=org_id, project_id=project_id, user_id=auth.user_id, body=body,
            preview=preview, manifest=manifest, executable_snapshot=executable_snapshot,
            idem=idem, intent_digest=intent_digest, extra_summary=extra_summary,
        )
        if deduplicated:
            return TestRunOut.model_validate(run)
        db.commit()
        if run.job_id is not None:
            execution_engine.dispatch_pending_jobs()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def record_manual_result(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultUpdate
    ) -> TestResultOut:
        return _record_manual_result(db, auth, project_id, run_id, result_id, body)

    @staticmethod
    def amend_manual_result(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultAmendRequest
    ) -> TestResultOut:
        return _amend_manual_result(db, auth, project_id, run_id, result_id, body)

    @staticmethod
    def upload_manual_attachment(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int,
        *, filename: str, content: bytes, content_type: str,
    ) -> ArtifactOut:
        return _upload_manual_attachment(
            db, auth, project_id, run_id, result_id, filename=filename, content=content, content_type=content_type
        )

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
    def rerun_failed(
        db: Session, auth: AuthContext, project_id: int, run_id: int, body: CaseRunRerunRequest | None = None
    ) -> TestRunOut:
        return rerun_failed_cases(db, auth, project_id, run_id, body)

    @staticmethod
    def inventory_legacy_manifests(db: Session, auth: AuthContext, project_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="owner")
        return inventory_legacy_manifests(db, project_id=project_id)
