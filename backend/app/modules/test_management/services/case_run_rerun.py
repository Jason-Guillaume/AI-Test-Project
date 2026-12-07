"""用例失败重跑双模式服务（D1 / D4 / C6）：
- original_manifest：仅当存在可验证的受限加密快照且当前授权/环境策略允许时重放历史配置，旧版不可验证清单要求重新确认；
- current_version：委托 CaseRunService.start 强制执行最新预览确认与环境策略检查。
"""
from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import compute_keyed_digest
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.execution.snapshot_service import create_execution_snapshot, resolve_authorized_snapshot
from app.modules.projects.models import Environment
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import CaseRunRerunRequest, CaseRunStart
from app.modules.test_management.services.case_run_executor import CASE_RUN_JOB_TYPE
from app.modules.test_management.services.execution_manifest import (
    MANIFEST_SCHEMA_VERSION,
    canonical_digest,
    compute_environment_config_revision,
)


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


def _verify_live_rerun_env_policy(
    db: Session, project_id: int, env_id: int | None, exe_env: dict[str, Any], req: CaseRunRerunRequest
) -> None:
    if env_id is None:
        return
    live_env = db.scalar(select(Environment).where(Environment.id == env_id, Environment.project_id == project_id))
    if live_env is None:
        raise AppError(422, "ENVIRONMENT_NOT_FOUND", "源运行目标环境已被删除，无法按原清单重跑")
    if live_env.is_production and not req.confirm_environment:
        raise AppError(422, "PRODUCTION_ENV_CONFIRM_REQUIRED", "向生产环境重跑自动测试必须显式确认（confirm_environment=true）")
    expected_rev = str(exe_env.get("config_revision") or "")
    if expected_rev and compute_environment_config_revision(live_env) != expected_rev:
        raise AppError(
            409,
            "RERUN_ENV_CONFIG_DRIFT",
            "源运行目标环境的地址/请求头/变量/生产标记已发生变化，无法直接按原清单重放；请改用 current_version 重新预览确认",
        )


def _prepare_original_rerun_bundle(
    db: Session,
    *,
    org_id: int,
    project_id: int,
    source: TestRun,
    failed_case_ids: list[int],
    req: CaseRunRerunRequest,
) -> tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]], list[int], int | None, str, str]:
    src_summary = source.summary_json or {}
    src_manifest = src_summary.get("execution_manifest")
    if not isinstance(src_manifest, dict) or not isinstance(src_manifest.get("targets"), list):
        raise AppError(
            422, "RERUN_ORIGINAL_UNAVAILABLE",
            "源运行缺少不可变执行清单快照，无法按原清单重跑；请改用 current_version 模式重新预览并重跑",
        )
    active_ids, unavailable_ids = _filter_active_case_ids(db, project_id, failed_case_ids)
    if unavailable_ids:
        raise AppError(
            422, "RERUN_ORIGINAL_UNAVAILABLE",
            f"失败目标中包含已归档或已删除用例（{unavailable_ids[:5]}），禁止按原清单重跑；请改用 current_version 模式",
        )
    failed_set = set(active_ids)
    pub_targets = [copy.deepcopy(t) for t in src_manifest["targets"] if isinstance(t, dict) and t.get("case_id") in failed_set]
    if not pub_targets:
        raise AppError(422, "RERUN_ORIGINAL_UNAVAILABLE", "源不可变清单中未找到失败目标快照，请改用 current_version 模式")

    env_snap = copy.deepcopy(src_manifest.get("environment") or {})
    env_id = env_snap.get("environment_id") if isinstance(env_snap.get("environment_id"), int) else source.environment_id
    auto_pub = [t for t in pub_targets if t.get("mode") == "auto"]

    exe_bundle: dict[str, Any] | None = None
    cred_refs: list[dict[str, Any]] = []
    if auto_pub:
        src_snap_id = src_summary.get("snapshot_id")
        if not src_snap_id:
            raise AppError(
                422, "RERUN_RECONFIRMATION_REQUIRED",
                "源运行属于旧版无加密快照清单，不可验证原始配置，请改用 current_version 重新预览确认",
            )
        src_snap, src_exe = resolve_authorized_snapshot(
            db, snapshot_id=int(src_snap_id), org_id=org_id, project_id=project_id, run_id=source.id, job_id=None
        )
        exe_env = copy.deepcopy(src_exe.get("environment") or {})
        _verify_live_rerun_env_policy(db, project_id, env_id, exe_env, req)
        exe_targets = [
            copy.deepcopy(t) for t in (src_exe.get("targets") or [])
            if isinstance(t, dict) and t.get("case_id") in failed_set
        ]
        cred_refs = list(src_snap.credential_refs_json or src_exe.get("credential_refs") or [])
        eff_cfg = compute_keyed_digest(
            {"mode": "original_manifest", "source_run_id": source.id, "environment": exe_env, "targets": exe_targets, "credential_refs": cred_refs},
            purpose="effective_config_version",
        )
        exe_bundle = {
            "schema_version": "exec-snapshot-v1", "project_id": project_id,
            "effective_config_version": eff_cfg, "environment": exe_env,
            "credential_refs": cred_refs, "targets": exe_targets,
        }
    else:
        if env_snap.get("is_production") and not req.confirm_environment:
            raise AppError(422, "PRODUCTION_ENV_CONFIRM_REQUIRED", "向生产环境重跑必须显式确认（confirm_environment=true）")
        eff_cfg = str(src_manifest.get("effective_config_version") or canonical_digest({"source_run_id": source.id, "targets": pub_targets}))

    src_digest = str(src_manifest.get("manifest_digest") or src_summary.get("manifest_digest") or "")
    rerun_manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION, "project_id": project_id,
        "execution_set_id": None, "execution_set_version": None,
        "effective_config_version": eff_cfg, "environment": env_snap,
        "credential_refs": cred_refs, "targets": pub_targets,
        "source_run_id": source.id, "source_manifest_digest": src_digest,
    }
    digest = canonical_digest(rerun_manifest)
    rerun_manifest["manifest_digest"] = digest
    if exe_bundle is not None:
        exe_bundle["manifest_digest"] = digest
    return rerun_manifest, exe_bundle, cred_refs, active_ids, env_id, digest, eff_cfg


def _start_from_original_manifest(
    db: Session, auth: AuthContext, project_id: int, source: TestRun, failed_case_ids: list[int], req: CaseRunRerunRequest
) -> TestRunOut:
    from app.modules.test_management.services.case_run_service import (
        RUN_TYPE,
        _check_existing_idempotent_run,
        _precreate_results,
        _scoped_idempotency_key,
    )

    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    rerun_manifest, exe_bundle, cred_refs, active_ids, env_id, digest, eff_cfg = _prepare_original_rerun_bundle(
        db, org_id=org_id, project_id=project_id, source=source, failed_case_ids=failed_case_ids, req=req
    )
    idem = _scoped_idempotency_key(project_id, auth.user_id, req.idempotency_key, scope=f"rerun:{source.id}")
    intent_digest = canonical_digest({
        "mode": "original_manifest", "source_run_id": source.id, "name": req.name.strip(),
        "confirm_environment": bool(req.confirm_environment), "manifest_digest": digest,
    })
    if idem:
        reused = _check_existing_idempotent_run(db, idem, intent_digest)
        if reused is not None:
            return reused

    selected_targets = rerun_manifest["targets"]
    auto = [t for t in selected_targets if t.get("mode") == "auto"]
    summary: dict[str, Any] = {
        "case_count": len(active_ids),
        "manual_count": sum(1 for t in selected_targets if t.get("mode") == "manual"),
        "auto_count": len(auto),
        "unique_auto_target_count": len({(t.get("dedupe_key") or t.get("case_id")) for t in auto}),
        "not_runnable_count": sum(1 for t in selected_targets if t.get("mode") in {"dedicated", "evidence"}),
        "manifest_digest": digest, "effective_config_version": eff_cfg, "intent_digest": intent_digest,
        "rerun_mode": "original_manifest", "source_run_id": source.id,
        "source_manifest_digest": rerun_manifest["source_manifest_digest"],
    }
    try:
        with db.begin_nested():
            run = ExecutionService.create_run(
                db, org_id=org_id, project_id=project_id, run_type=RUN_TYPE, user_id=auth.user_id,
                name=req.name.strip() or f"原清单失败重跑：源运行 #{source.id}", environment_id=env_id,
            )
            run.import_idempotency_key = idem
            run.intent_digest = intent_digest
            run.summary_json = {"status": "running", **summary, "execution_manifest": rerun_manifest}
            db.flush()
    except IntegrityError:
        if idem:
            reused = _check_existing_idempotent_run(db, idem, intent_digest)
            if reused is not None:
                return reused
        raise

    _precreate_results(db, run, rerun_manifest)
    if auto and exe_bundle is not None:
        snap = create_execution_snapshot(
            db, org_id=org_id, project_id=project_id, run_id=run.id, job_id=None,
            purpose="case_run_rerun", effective_config_version=eff_cfg,
            manifest_digest=digest, executable_payload=exe_bundle,
            credential_refs=cred_refs, created_by=auth.user_id,
        )
        run.summary_json = {**run.summary_json, "snapshot_id": snap.id}
        job, _ = execution_engine.submit_job(
            db, org_id=org_id, project_id=project_id, job_type=CASE_RUN_JOB_TYPE, user_id=auth.user_id,
            payload={
                "run_id": run.id, "snapshot_id": snap.id, "environment_id": env_id,
                "execution_mode": "serial", "max_concurrency": 3, "timeout_seconds": 30.0,
                "manifest_digest": digest, "effective_config_version": eff_cfg,
                "execution_manifest": rerun_manifest, "summary": summary,
            },
            concurrency_key=f"case-run:{run.id}", is_idempotent=False, max_retries=0,
            timeout_seconds=int(30.0 * max(len(auto), 1)) + 60, auto_dispatch=False,
        )
        snap.job_id = job.id
        run.job_id = job.id
    db.commit()
    if run.job_id is not None:
        execution_engine.dispatch_pending_jobs()
    db.refresh(run)
    return TestRunOut.model_validate(run)


def rerun_failed_cases(
    db: Session, auth: AuthContext, project_id: int, run_id: int, req: CaseRunRerunRequest | None = None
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
        case_ids=active_ids, environment_id=env_id,
        name=options.name.strip() or f"失败重跑：源运行 #{run_id}",
        preview_digest=options.preview_digest,
        confirm_environment=options.confirm_environment,
        idempotency_key=options.idempotency_key,
    )
    return CaseRunService.start(
        db, auth, project_id, body, extra_summary={"rerun_mode": "current_version", "source_run_id": run_id}
    )
