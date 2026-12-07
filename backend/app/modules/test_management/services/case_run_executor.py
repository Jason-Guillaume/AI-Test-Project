"""用例直接运行的后台执行器：仅解密授权加密快照执行、出站前全维度围栏、Worker 所有权控制与崩溃隔离。"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.execution.snapshot_service import resolve_authorized_snapshot
from app.modules.test_management.services.case_run_fence import (
    claim_and_mark_dispatched,
    mark_claim_terminal,
    verify_runtime_fence,
)
from app.modules.test_management.services.case_run_finalizer import (
    build_target_metrics,
    finalize_case_run_atomic,
    finish_run_if_complete,
    now_iso,
    record_blocked_targets,
    record_cancelled_group,
)
from app.modules.test_management.services.common import execute_api_step
from app.modules.test_management.services.scenario_service import ScenarioService

__all__ = ["CASE_RUN_JOB_TYPE", "execute_case_run_job", "finalize_case_run", "finalize_case_run_atomic"]

CASE_RUN_JOB_TYPE = "case_run"


def _op_key(run_id: int, first: dict[str, Any]) -> str:
    return f"run:{run_id}:op:{first.get('group_id') or first.get('dedupe_key') or first.get('case_id')}"


def _api_obj_from_executable_snapshot(snap: dict[str, Any]) -> Any:
    return SimpleNamespace(
        id=int(snap["api_id"]), method=str(snap["method"]), path=str(snap["path"]),
        headers=dict(snap.get("headers") or {}), query_params=dict(snap.get("query_params") or {}),
        path_params=dict(snap.get("path_params") or {}), cookies=dict(snap.get("cookies") or {}),
        auth_config=dict(snap.get("auth_config") or {}), body_type=str(snap.get("body_type") or "none"),
        body_content=snap.get("body_content"), version=int(snap.get("version") or 1),
    )


def _run_api_from_snapshot(
    db: Any, project_id: int, t: dict[str, Any], exe_env: dict[str, Any], timeout: float
) -> tuple[str, int, str, str, list]:
    snap = t.get("asset_snapshot")
    if not isinstance(snap, dict):
        return "error", 0, "未发起外部请求", "缺少已授权加密接口快照，拒绝回退可变定义", []
    api_obj = _api_obj_from_executable_snapshot(snap)
    data = t.get("case_test_data") if isinstance(t.get("case_test_data"), dict) else {}
    assertions = list(t.get("case_assertions") or [])
    is_idempotent = bool(t.get("is_idempotent", False))
    ok, elapsed, log, err = execute_api_step(
        db, project_id=project_id, api=api_obj, base_url=str(exe_env.get("base_url") or ""),
        env_headers=dict(exe_env.get("headers") or {}), context_vars={**dict(exe_env.get("variables") or {}), **data},
        assertions=assertions, extract_rules=[], body_override=data.get("body"),
        timeout_seconds=timeout, is_idempotent=is_idempotent, max_retries=0,
    )
    return ("passed" if ok else "failed"), elapsed, f"HTTP {log.get('status_code', '-')}", err, [log]


def _run_scenario_from_snapshot(
    db: Any, project_id: int, run: TestRun, first: dict[str, Any], exe_env: dict[str, Any], timeout: float,
    *, ctx: ExecutionContext, group: list[dict[str, Any]], cred_refs: list[dict[str, Any]],
    started: str, shared: list[int], manifest_digest: str, intended_cfg: str, observed: dict[str, Any],
) -> tuple[bool, int, str]:
    snap = first.get("asset_snapshot")
    if not isinstance(snap, dict):
        return False, 0, "缺少已授权加密场景快照，拒绝回退可变定义"
    sc_obj: Any = SimpleNamespace(
        id=int(snap["scenario_id"]), version=int(snap["version"]), name=str(snap["name"]),
        input_params=dict(snap.get("input_params") or {}), setup_steps=list(snap.get("setup_steps") or []),
        steps=list(snap.get("steps") or []), teardown_steps=list(snap.get("teardown_steps") or []),
        assertions=list(snap.get("assertions") or []), stop_on_failure=bool(snap.get("stop_on_failure", True)),
    )
    api_snaps = {
        int(k): _api_obj_from_executable_snapshot(v)
        for k, v in (snap.get("step_api_snapshots") or {}).items()
        if isinstance(v, dict)
    }

    def _step_fence(_stage: str, step: dict[str, Any]) -> tuple[bool, str]:
        step_aid = step.get("api_definition_id")
        ok_step, err_step, _ = verify_runtime_fence(
            db, ctx=ctx, project_id=project_id, group=group, exe_env=exe_env, cred_refs=cred_refs,
            intended_config_version=intended_cfg, extra_api_ids={int(step_aid)} if step_aid is not None else None,
        )
        return ok_step, err_step

    extra_vars = {**dict(exe_env.get("variables") or {}), **(first.get("case_test_data") if isinstance(first.get("case_test_data"), dict) else {})}
    return ScenarioService.run_scenario_into_run(
        db, project_id=project_id, sc=sc_obj, run=run,
        base_url=str(exe_env.get("base_url") or ""), env_headers=dict(exe_env.get("headers") or {}),
        initial_vars=extra_vars, timeout_seconds=timeout, case_id=first["case_id"], case_title=first["case_title"],
        api_snapshots=api_snaps, step_fence_fn=_step_fence, strict_snapshots=True,
        metrics_extra=build_target_metrics(
            first, project_id=project_id, run_id=run.id, environment_id=run.environment_id,
            started_at=started, finished_at=now_iso(), shared_with_case_ids=shared,
            manifest_digest=manifest_digest, **observed,
        ),
    )


def _record_group_fence_error(
    db: Any, run: TestRun, group: list[dict[str, Any]], *, ctx: ExecutionContext,
    project_id: int, started: str, err: str, manifest_digest: str, observed: dict[str, Any],
) -> None:
    if not ctx.verify_ownership(db):
        return
    for t in group:
        ExecutionService.add_result(
            db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="error",
            actual_result="未发起外部请求", error_message=redact_sensitive_text(err),
            metrics_json=build_target_metrics(
                t, project_id=project_id, run_id=run.id, environment_id=run.environment_id,
                started_at=started, finished_at=now_iso(), fenced_blocked=True, block_reason=err,
                manifest_digest=manifest_digest, job_id=ctx.job_id, **observed,
            ),
        )
    db.commit()


def _execute_group(
    ctx: ExecutionContext, run_id: int, project_id: int, group: list[dict[str, Any]],
    exe_env: dict[str, Any], cred_refs: list[dict[str, Any]], timeout: float,
    *, manifest_digest: str, intended_cfg: str,
) -> None:
    """在独立会话中校验全维度围栏、落盘派发权并执行唯一目标组；过期 Worker 禁止出站与提交。"""
    first = group[0]
    op_key = _op_key(run_id, first)
    is_idemp = first.get("shared_execution_policy") == "allow" or bool(first.get("is_idempotent", False))
    started = now_iso()

    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        if run is None:
            return
        ok_fence, fence_err, observed = verify_runtime_fence(
            db, ctx=ctx, project_id=project_id, group=group, exe_env=exe_env,
            cred_refs=cred_refs, intended_config_version=intended_cfg,
        )
        if not ok_fence:
            _record_group_fence_error(
                db, run, group, ctx=ctx, project_id=project_id, started=started,
                err=fence_err, manifest_digest=manifest_digest, observed=observed,
            )
            return

        ok_claim, claim_err = claim_and_mark_dispatched(
            db, project_id=project_id, run_id=run_id, ctx=ctx, operation_key=op_key,
            is_idempotent=is_idemp, intended_config_version=intended_cfg,
            observed_config_version=str(observed.get("observed_config_version") or ""),
        )
        if not ok_claim:
            _record_group_fence_error(
                db, run, group, ctx=ctx, project_id=project_id, started=started,
                err=claim_err, manifest_digest=manifest_digest, observed=observed,
            )
            return

        shared = [t["case_id"] for t in group[1:]]
        extra_outcome: dict[str, Any] = {}
        try:
            if first["asset_type"] == "scenario":
                ok, ms, err = _run_scenario_from_snapshot(
                    db, project_id, run, first, exe_env, timeout, ctx=ctx, group=group, cred_refs=cred_refs,
                    started=started, shared=shared, manifest_digest=manifest_digest, intended_cfg=intended_cfg, observed=observed,
                )
                if not mark_claim_terminal(db, run_id=run_id, ctx=ctx, operation_key=op_key, state="committed"):
                    db.rollback()
                    return
                status, actual, logs = ("passed" if ok else "failed"), "", []
                if not shared:
                    db.commit()
                    return
                group = group[1:]
            else:
                status, ms, actual, err, logs = _run_api_from_snapshot(db, project_id, first, exe_env, timeout)
        except Exception as exc:  # noqa: BLE001
            is_side_effect = not is_idemp
            status, ms, logs = "error", 0, []
            actual = "执行过程发生未明中断，状态未知待人工对账（未自动重放）" if is_side_effect else "执行异常"
            err = redact_sensitive_text(str(exc))[:500]
            extra_outcome = {"outcome_certainty": "unknown" if is_side_effect else "failed", "requires_reconciliation": is_side_effect}

        term_state = "ambiguous_unknown" if extra_outcome.get("requires_reconciliation") else "committed"
        if not mark_claim_terminal(db, run_id=run_id, ctx=ctx, operation_key=op_key, state=term_state):
            db.rollback()
            return
        finished = now_iso()
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status=status, duration_ms=ms,
                actual_result=actual, error_message=redact_sensitive_text(err), step_logs=logs,
                metrics_json=build_target_metrics(
                    t, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                    started_at=started, finished_at=finished, shared_execution=len(group) > 1 or t is not first,
                    job_id=ctx.job_id, manifest_digest=manifest_digest, **observed, **extra_outcome,
                ),
            )
        db.commit()


def _groups(targets: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for t in targets:
        grouped.setdefault(t.get("dedupe_key") or f"{t['asset_type']}:{t['asset_id']}:{t['case_id']}", []).append(t)
    return list(grouped.values())


def finalize_case_run(db: Any, run: TestRun, summary_extra: dict[str, Any]) -> None:
    """向后兼容入口：统一委托至原子幂等收尾例程。"""
    finalize_case_run_atomic(db, run.id, summary_extra)


def _load_job_snapshot(
    job_id: int, ctx: ExecutionContext
) -> tuple[dict[str, Any] | None, dict[str, Any], list[dict[str, Any]], JobExecutionOutcome | None]:
    with SessionLocal() as db:
        if not ctx.verify_ownership(db):
            return None, {}, [], JobExecutionOutcome(status="failed", error_message="Worker 租约所有权校验失败，未启动执行")
        job = db.get(Job, job_id)
        if job is None:
            return None, {}, [], JobExecutionOutcome(status="failed", error_message="执行任务不存在")
        payload = dict(job.payload or {})
        org_id, project_id, run_id = job.organization_id, job.project_id, int(payload["run_id"])
        manifest = payload.get("execution_manifest") or {}
        manifest_digest = str(payload.get("manifest_digest") or manifest.get("manifest_digest") or "")
        intended_cfg = str(payload.get("effective_config_version") or manifest.get("effective_config_version") or "")
        snapshot_id = payload.get("snapshot_id")
        if not snapshot_id:
            reason = "执行围栏拦截：旧版或缺失加密执行快照的清单不可验证，需重新预览确认后再执行"
            pub_auto = [t for t in (manifest.get("targets") or payload.get("targets") or []) if t.get("mode") == "auto"]
            record_blocked_targets(run_id, project_id, pub_auto, ctx=ctx, reason=reason, manifest_digest=manifest_digest, intended_cfg=intended_cfg)
            status = finish_run_if_complete(ctx, run_id, {**(payload.get("summary") or {}), "blocked_reason": reason})
            return None, {}, [], JobExecutionOutcome(status="succeeded", result_summary={"run_id": run_id, "run_status": status})
        try:
            snap_row, exe_payload = resolve_authorized_snapshot(
                db, snapshot_id=int(snapshot_id), org_id=org_id, project_id=project_id, run_id=run_id,
                job_id=job_id, expected_manifest_digest=manifest_digest, expected_effective_config_version=intended_cfg,
            )
        except AppError as exc:
            pub_auto = [t for t in (manifest.get("targets") or []) if t.get("mode") == "auto"]
            record_blocked_targets(run_id, project_id, pub_auto, ctx=ctx, reason=exc.message, manifest_digest=manifest_digest, intended_cfg=intended_cfg)
            status = finish_run_if_complete(ctx, run_id, {**(payload.get("summary") or {}), "blocked_reason": exc.message})
            return None, {}, [], JobExecutionOutcome(status="succeeded", result_summary={"run_id": run_id, "run_status": status})
        meta = {"project_id": project_id, "run_id": run_id, "manifest_digest": manifest_digest, "intended_cfg": intended_cfg, "payload": payload}
        return meta, exe_payload, list(snap_row.credential_refs_json or exe_payload.get("credential_refs") or []), None


def execute_case_run_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    meta, exe_payload, cred_refs, early = _load_job_snapshot(job_id, ctx)
    if early is not None or meta is None:
        return early or JobExecutionOutcome(status="failed", error_message="执行快照加载失败")
    payload, project_id, run_id = meta["payload"], meta["project_id"], meta["run_id"]
    manifest_digest, intended_cfg = meta["manifest_digest"], meta["intended_cfg"]
    exe_env = dict(exe_payload.get("environment") or {})
    groups = _groups([t for t in (exe_payload.get("targets") or []) if t.get("mode") == "auto"])
    timeout = float(payload.get("timeout_seconds") or 15.0)
    parallel = payload.get("execution_mode") == "parallel"
    workers = max(1, min(int(payload.get("max_concurrency") or 1), len(groups) or 1)) if parallel else 1
    cancelled, completed, progress_lock, begin = False, 0, threading.Lock(), time.monotonic()

    def _one(group: list[dict[str, Any]]) -> None:
        nonlocal cancelled, completed
        if cancelled or ctx.is_cancel_requested():
            cancelled = True
            record_cancelled_group(ctx, run_id, group, manifest_digest)
        else:
            _execute_group(ctx, run_id, project_id, group, exe_env, cred_refs, timeout, manifest_digest=manifest_digest, intended_cfg=intended_cfg)
        with progress_lock:
            completed += 1
            pct = int(completed * 100 / max(len(groups), 1))
        ctx.heartbeat(progress=pct)

    if workers == 1:
        for grp in groups:
            _one(grp)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"case-run-{run_id}") as pool:
            list(pool.map(_one, groups))
    status = finish_run_if_complete(ctx, run_id, {
        **(payload.get("summary") or {}), "execution_mode": "parallel" if parallel else "serial",
        "max_concurrency": workers, "wall_clock_ms": int((time.monotonic() - begin) * 1000),
    })
    if cancelled:
        return JobExecutionOutcome(status="cancelled", error_message="用户取消运行")
    return JobExecutionOutcome(status="succeeded", result_summary={"run_id": run_id, "run_status": status})


execution_engine.register_handler(CASE_RUN_JOB_TYPE, execute_case_run_job)
