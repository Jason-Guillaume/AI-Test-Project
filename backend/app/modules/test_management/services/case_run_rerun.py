"""用例失败重跑双模式服务（C6）：显式区分 original_manifest（原不可变清单）与 current_version（当前最新版本）。"""
from __future__ import annotations

import copy
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import CaseRunRerunRequest, CaseRunStart
from app.modules.test_management.services.case_run_executor import CASE_RUN_JOB_TYPE
from app.modules.test_management.services.execution_manifest import canonical_digest


def _collect_failed_case_ids(db: Session, run_id: int) -> list[int]:
    rows = db.scalars(
        select(TestResult.case_id).where(
            TestResult.run_id == run_id,
            TestResult.is_final.is_(True),
            TestResult.case_id.is_not(None),
            TestResult.status.in_(["failed", "error", "blocked"]),
        )
    ).all()
    return [int(cid) for cid in dict.fromkeys(rows) if cid is not None]


def _filter_active_case_ids(db: Session, project_id: int, case_ids: list[int]) -> tuple[list[int], list[int]]:
    rows = db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.id.in_(case_ids))).all()
    active = {c.id for c in rows if c.deleted_at is None and c.archived_at is None}
    return [cid for cid in case_ids if cid in active], [cid for cid in case_ids if cid not in active]


def _build_rerun_manifest(
    db: Session,
    project_id: int,
    source: TestRun,
    failed_case_ids: list[int],
    req: CaseRunRerunRequest,
) -> tuple[dict[str, Any], list[int], list[dict[str, Any]], dict[str, Any], str]:
    src_summary = source.summary_json or {}
    src_manifest = src_summary.get("execution_manifest")
    if not isinstance(src_manifest, dict) or not isinstance(src_manifest.get("targets"), list):
        raise AppError(
            422,
            "RERUN_ORIGINAL_UNAVAILABLE",
            "源运行缺少不可变执行清单快照，无法按原清单重跑；请改用 current_version 模式重跑当前版本",
        )
    active_ids, unavailable_ids = _filter_active_case_ids(db, project_id, failed_case_ids)
    if unavailable_ids:
        raise AppError(
            422,
            "RERUN_ORIGINAL_UNAVAILABLE",
            f"失败目标中包含已归档或已删除用例（{unavailable_ids[:5]}），禁止按原清单重跑；请改用 current_version 模式",
        )
    failed_set = set(active_ids)
    selected_targets = [
        copy.deepcopy(t) for t in src_manifest["targets"]
        if isinstance(t, dict) and t.get("case_id") in failed_set
    ]
    if not selected_targets:
        raise AppError(
            422,
            "RERUN_ORIGINAL_UNAVAILABLE",
            "源不可变清单中未找到失败目标快照，请改用 current_version 模式",
        )
    env_snap = copy.deepcopy(src_manifest.get("environment") or {})
    if env_snap.get("is_production") and not req.confirm_environment:
        raise AppError(422, "PRODUCTION_ENV_CONFIRM_REQUIRED", "向生产环境重跑自动测试必须显式确认（confirm_environment=true）")

    src_digest = str(src_manifest.get("manifest_digest") or src_summary.get("manifest_digest") or "")
    digest = canonical_digest({
        "mode": "original_manifest",
        "source_run_id": source.id,
        "environment": env_snap,
        "targets": selected_targets,
    })
    rerun_manifest: dict[str, Any] = {
        "schema_version": str(src_manifest.get("schema_version") or "manifest-v1"),
        "project_id": project_id,
        "execution_set_id": None,
        "execution_set_version": None,
        "environment": env_snap,
        "targets": selected_targets,
        "source_run_id": source.id,
        "source_manifest_digest": src_digest,
        "manifest_digest": digest,
    }
    return rerun_manifest, active_ids, selected_targets, env_snap, digest


def _start_from_original_manifest(
    db: Session,
    auth: AuthContext,
    project_id: int,
    source: TestRun,
    failed_case_ids: list[int],
    req: CaseRunRerunRequest,
) -> TestRunOut:
    from app.modules.test_management.services.case_run_service import (
        RUN_TYPE,
        _precreate_results,
        _scoped_idempotency_key,
    )

    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    rerun_manifest, active_ids, selected_targets, env_snap, digest = _build_rerun_manifest(
        db, project_id, source, failed_case_ids, req
    )
    idem = _scoped_idempotency_key(project_id, auth.user_id, req.idempotency_key)
    if idem:
        existing = db.scalar(select(TestRun).where(TestRun.import_idempotency_key == idem))
        if existing is not None:
            return TestRunOut.model_validate(existing)

    auto = [t for t in selected_targets if t.get("mode") == "auto"]
    manual_cnt = sum(1 for t in selected_targets if t.get("mode") == "manual")
    not_run_cnt = sum(1 for t in selected_targets if t.get("mode") in {"dedicated", "evidence"})
    fencing_token = uuid.uuid4().hex
    env_id = env_snap.get("id") if isinstance(env_snap.get("id"), int) else source.environment_id
    summary: dict[str, Any] = {
        "case_count": len(active_ids),
        "manual_count": manual_cnt,
        "auto_count": len(auto),
        "unique_auto_target_count": len({(t.get("dedupe_key") or t.get("case_id")) for t in auto}),
        "not_runnable_count": not_run_cnt,
        "manifest_digest": digest,
        "fencing_token": fencing_token,
        "rerun_mode": "original_manifest",
        "source_run_id": source.id,
        "source_manifest_digest": rerun_manifest["source_manifest_digest"],
    }
    run = ExecutionService.create_run(
        db, org_id=org_id, project_id=project_id, run_type=RUN_TYPE, user_id=auth.user_id,
        name=req.name.strip() or f"原清单失败重跑：源运行 #{source.id}", environment_id=env_id,
    )
    run.import_idempotency_key = idem
    run.summary_json = {"status": "running", **summary, "execution_manifest": rerun_manifest}
    _precreate_results(db, run, rerun_manifest)
    if auto:
        job, _ = execution_engine.submit_job(
            db, org_id=org_id, project_id=project_id, job_type=CASE_RUN_JOB_TYPE, user_id=auth.user_id,
            payload={
                "run_id": run.id, "environment_id": env_id, "execution_mode": "serial",
                "max_concurrency": 3, "timeout_seconds": 30.0,
                "manifest_digest": digest, "fencing_token": fencing_token,
                "execution_manifest": rerun_manifest, "summary": summary,
            },
            concurrency_key=f"case-run:{run.id}", is_idempotent=False, max_retries=0,
            timeout_seconds=int(30.0 * max(len(auto), 1)) + 60, auto_dispatch=False,
        )
        run.job_id = job.id
    db.commit()
    if auto:
        execution_engine.dispatch_pending_jobs()
    db.refresh(run)
    return TestRunOut.model_validate(run)


def rerun_failed_cases(
    db: Session,
    auth: AuthContext,
    project_id: int,
    run_id: int,
    req: CaseRunRerunRequest | None = None,
) -> TestRunOut:
    """按显式模式（original_manifest 或 current_version）重跑历史运行中的失败/阻塞用例。"""
    from app.modules.test_management.services.case_run_service import CaseRunService

    require_project_role(db, auth, project_id, min_role="tester")
    source = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
    if source is None:
        raise AppError(404, "RUN_NOT_FOUND", "源运行记录不存在")
    failed = _collect_failed_case_ids(db, run_id)
    if not failed:
        raise AppError(400, "NO_FAILED_CASES_TO_RERUN", "源运行记录中没有可重跑的失败用例")
    options = req or CaseRunRerunRequest()
    if options.mode == "original_manifest":
        return _start_from_original_manifest(db, auth, project_id, source, failed, options)

    active_ids, _ = _filter_active_case_ids(db, project_id, failed)
    if not active_ids:
        raise AppError(422, "RERUN_TARGETS_UNAVAILABLE", "源运行中的失败用例均已归档或删除，无可重跑目标")
    env_id = options.environment_id if options.environment_id is not None else source.environment_id
    body = CaseRunStart(
        case_ids=active_ids,
        environment_id=env_id,
        name=options.name.strip() or f"失败重跑：源运行 #{run_id}",
        confirm_environment=options.confirm_environment,
        idempotency_key=options.idempotency_key,
    )
    return CaseRunService.start(
        db, auth, project_id, body, extra_summary={"rerun_mode": "current_version", "source_run_id": run_id}
    )
