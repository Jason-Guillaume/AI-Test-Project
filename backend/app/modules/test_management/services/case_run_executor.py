"""用例直接运行的后台执行器：基于不可变执行清单运行、版本围栏防漂移、单调进度与崩溃隔离。

- 严格按照启动时冻结的 execution_manifest 快照执行，不读取运行期被篡改的可变用例/接口/场景行；
- 执行外部请求前校验目标未被删除/归档且环境基础地址未被篡改，否则 fail-closed 拦截且不发出 HTTP 请求；
- 仅当 shared_execution_policy == 'allow' 时共享一次物理执行，副作用操作绝不跨用例去重；
- 有界并行使用独立会话与线程安全单调完成计数器；副作用组发生未明崩溃时记录 unknown 待对账，绝不自动重放。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import SessionLocal
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import Job, TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import Environment
from app.modules.reports.models import Report
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.test_management.services.common import execute_api_step, resolve_env_context
from app.modules.test_management.services.scenario_service import ScenarioService

CASE_RUN_JOB_TYPE = "case_run"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _target_metrics(
    t: dict[str, Any], *, project_id: int, run_id: int, environment_id: int | None, **extra: Any
) -> dict[str, Any]:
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


def _api_obj_from_snapshot(db: Any, project_id: int, snap: dict[str, Any]) -> Any:
    """从不可变清单快照构造只读接口对象，仅当快照含脱敏头时回查经授权的原始头（绝不把密钥写入载荷）。"""
    headers = dict(snap.get("headers") or {})
    if snap.get("has_redacted_headers"):
        live = db.scalar(select(ApiDefinition).where(
            ApiDefinition.id == int(snap["api_id"]), ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        ))
        if live is None:
            return None
        headers = dict(live.headers or {})
    return SimpleNamespace(
        id=int(snap["api_id"]),
        method=str(snap["method"]),
        path=str(snap["path"]),
        headers=headers,
        query_params=dict(snap.get("query_params") or {}),
        body_type=str(snap.get("body_type") or "none"),
        body_content=snap.get("body_content"),
        version=int(snap.get("version") or 1),
    )


def _fence_before_execution(
    db: Any, project_id: int, group: list[dict[str, Any]], manifest_env: dict[str, Any]
) -> tuple[bool, str, dict[str, Any]]:
    """执行前版本与授权围栏：校验环境未漂移、用例未归档/删除、资产仍有效；失败即 fail-closed 拦截。"""
    env_id = manifest_env.get("environment_id")
    if env_id is not None:
        live_env = db.scalar(select(Environment).where(Environment.id == int(env_id), Environment.project_id == project_id))
        if live_env is None:
            return False, "执行围栏拦截：目标环境已被删除，未发起外部请求", {}
        if live_env.base_url != manifest_env.get("base_url"):
            return False, "执行围栏拦截：目标环境地址在排队期间发生变更，未发起外部请求", {}

    case_ids = [int(t["case_id"]) for t in group]
    live_cases = {
        c.id: c
        for c in db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id, TestCase.id.in_(case_ids),
                TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None),
            )
        ).all()
    }
    if len(live_cases) != len(set(case_ids)):
        return False, "执行围栏拦截：关联用例在排队期间已被归档或删除，未发起外部请求", {}

    first = group[0]
    if first["asset_type"] == "api_definition":
        live_api = db.scalar(select(ApiDefinition).where(
            ApiDefinition.id == int(first["asset_id"]), ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        ))
        if live_api is None:
            return False, "执行围栏拦截：关联接口已被删除，未发起外部请求", {}
        return True, "", {"observed_asset_revision": str(live_api.version), "observed_case_versions": {cid: c.version for cid, c in live_cases.items()}}
    if first["asset_type"] == "scenario":
        live_sc = db.scalar(select(BusinessScenario).where(
            BusinessScenario.id == int(first["asset_id"]), BusinessScenario.project_id == project_id, BusinessScenario.deleted_at.is_(None)
        ))
        if live_sc is None:
            return False, "执行围栏拦截：关联业务场景已被删除，未发起外部请求", {}
        return True, "", {"observed_asset_revision": str(live_sc.version), "observed_case_versions": {cid: c.version for cid, c in live_cases.items()}}
    return True, "", {}


def _run_api_from_manifest(
    db: Any, project_id: int, t: dict[str, Any], env: tuple, timeout: float
) -> tuple[str, int, str, str, list]:
    base_url, headers, base_vars = env
    snap = t.get("asset_snapshot")
    if isinstance(snap, dict):
        api_obj = _api_obj_from_snapshot(db, project_id, snap)
        data = t.get("case_test_data") if isinstance(t.get("case_test_data"), dict) else {}
        assertions = list(t.get("case_assertions") or [])
        is_idempotent = bool(t.get("is_idempotent", False))
    else:
        api_obj = db.scalar(select(ApiDefinition).where(
            ApiDefinition.id == t["asset_id"], ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
        ))
        case = db.get(TestCase, t["case_id"])
        if case is None:
            return "error", 0, "", "关联用例已不存在，未执行", []
        data = case.test_data if isinstance(case.test_data, dict) else {}
        assertions = case.assertions or []
        is_idempotent = bool(case.is_idempotent)
    if api_obj is None:
        return "error", 0, "", "关联接口已不存在，未执行", []
    ok, elapsed, log, err = execute_api_step(
        db, project_id=project_id, api=api_obj, base_url=base_url, env_headers=headers,
        context_vars={**base_vars, **data}, assertions=assertions, extract_rules=[],
        body_override=data.get("body"), timeout_seconds=timeout, is_idempotent=is_idempotent, max_retries=0,
    )
    return ("passed" if ok else "failed"), elapsed, f"HTTP {log.get('status_code', '-')}", err, [log]


def _run_scenario_from_manifest(
    db: Any, project_id: int, run: TestRun, first: dict[str, Any], env: tuple, timeout: float,
    *, started: str, shared: list[int], manifest_digest: str, observed: dict[str, Any],
) -> tuple[bool, int, str]:
    snap = first.get("asset_snapshot")
    if isinstance(snap, dict):
        sc_obj: Any = SimpleNamespace(
            id=int(snap["scenario_id"]), version=int(snap["version"]), name=str(snap["name"]),
            input_params=dict(snap.get("input_params") or {}),
            setup_steps=list(snap.get("setup_steps") or []),
            steps=list(snap.get("steps") or []),
            teardown_steps=list(snap.get("teardown_steps") or []),
            assertions=list(snap.get("assertions") or []),
            stop_on_failure=bool(snap.get("stop_on_failure", True)),
        )
        api_snaps = {
            int(k): _api_obj_from_snapshot(db, project_id, v)
            for k, v in (snap.get("step_api_snapshots") or {}).items()
            if isinstance(v, dict)
        }
    else:
        sc_obj = db.scalar(select(BusinessScenario).where(
            BusinessScenario.id == first["asset_id"], BusinessScenario.project_id == project_id, BusinessScenario.deleted_at.is_(None)
        ))
        api_snaps = None
    if sc_obj is None:
        return False, 0, "关联业务场景已不存在，未执行"
    extra_vars = {**env[2], **(first.get("case_test_data") if isinstance(first.get("case_test_data"), dict) else {})}
    return ScenarioService.run_scenario_into_run(
        db, project_id=project_id, sc=sc_obj, run=run, base_url=env[0], env_headers=env[1], initial_vars=extra_vars,
        timeout_seconds=timeout, case_id=first["case_id"], case_title=first["case_title"],
        api_snapshots=api_snaps,
        metrics_extra=_target_metrics(
            first, project_id=project_id, run_id=run.id, environment_id=run.environment_id,
            started_at=started, finished_at=_now(), shared_with_case_ids=shared,
            manifest_digest=manifest_digest, **observed,
        ),
    )


def _execute_group(
    job_id: int, run_id: int, project_id: int, group: list[dict[str, Any]],
    env: tuple, timeout: float, *, manifest_env: dict[str, Any], manifest_digest: str,
) -> None:
    """在独立会话中校验围栏并执行一个唯一目标组，副作用组发生未明崩溃时落库 unknown 待对账。"""
    first = group[0]
    started = _now()
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        if run is None:
            return
        ok_fence, fence_err, observed = _fence_before_execution(db, project_id, group, manifest_env)
        if not ok_fence:
            finished = _now()
            for t in group:
                ExecutionService.add_result(
                    db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="error",
                    actual_result="未发起外部请求", error_message=fence_err,
                    metrics_json=_target_metrics(
                        t, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                        started_at=started, finished_at=finished, fenced_blocked=True,
                        manifest_digest=manifest_digest, job_id=job_id,
                    ),
                )
            db.commit()
            return

        shared = [t["case_id"] for t in group[1:]]
        try:
            if first["asset_type"] == "scenario":
                ok, ms, err = _run_scenario_from_manifest(
                    db, project_id, run, first, env, timeout,
                    started=started, shared=shared, manifest_digest=manifest_digest, observed=observed,
                )
                status, actual, logs = ("passed" if ok else "failed"), "", []
                db.commit()
                if not shared:
                    return
                group = group[1:]
            else:
                status, ms, actual, err, logs = _run_api_from_manifest(db, project_id, first, env, timeout)
            extra_outcome: dict[str, Any] = {}
        except Exception as exc:  # noqa: BLE001
            is_side_effect = first.get("shared_execution_policy") != "allow" and not bool(first.get("is_idempotent", False))
            status, ms, logs = "error", 0, []
            actual = "执行过程发生未明中断，状态未知待人工对账（未自动重放）" if is_side_effect else "执行异常"
            err = str(exc)[:500]
            extra_outcome = {
                "outcome_certainty": "unknown" if is_side_effect else "failed",
                "requires_reconciliation": is_side_effect,
            }

        finished = _now()
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status=status, duration_ms=ms,
                actual_result=actual, error_message=err, step_logs=logs,
                metrics_json=_target_metrics(
                    t, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                    started_at=started, finished_at=finished,
                    shared_execution=len(group) > 1 or t is not first, job_id=job_id,
                    manifest_digest=manifest_digest, **observed, **extra_outcome,
                ),
            )
        db.commit()


def _record_cancelled(run_id: int, group: list[dict[str, Any]], manifest_digest: str) -> None:
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        if run is None:
            return
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="cancelled",
                actual_result="运行已取消，未执行",
                metrics_json=_target_metrics(
                    t, project_id=run.project_id, run_id=run_id, environment_id=run.environment_id,
                    manifest_digest=manifest_digest,
                ),
            )
        db.commit()


def _groups(targets: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for t in targets:
        grouped.setdefault(t.get("dedupe_key") or f"{t['asset_type']}:{t['asset_id']}:{t['case_id']}", []).append(t)
    return list(grouped.values())


def finalize_case_run_atomic(db: Any, run_id: int, summary_extra: dict[str, Any]) -> TestRun:
    """行锁串行化 + 幂等终态收尾（Worker 与手工完成共用唯一例程，保障最多生成一份终态报告）。"""
    run = db.scalar(select(TestRun).where(TestRun.id == run_id).with_for_update())
    if run is None:
        raise ValueError(f"TestRun #{run_id} 不存在")
    if run.finished_at is not None:
        return run
    preserved = {
        k: v for k, v in (run.summary_json or {}).items()
        if k in {"execution_manifest", "manifest_digest", "intent_digest", "fencing_token", "rerun_mode", "source_run_id"}
    }
    ExecutionService.finalize_run(db, run, summary_extra={**preserved, **summary_extra})
    run.version = (run.version or 1) + 1
    existing_rep = db.scalar(
        select(Report.id).where(
            Report.run_id == run.id, Report.report_type == "case_run", Report.deleted_at.is_(None)
        )
    )
    if existing_rep is None:
        try:
            with db.begin_nested():
                db.add(Report(
                    project_id=run.project_id, run_id=run.id, report_type="case_run",
                    title=f"测试报告：{run.name}",
                    summary_json={**run.summary_json, "total": run.total_count, "passed": run.passed_count, "failed": run.failed_count},
                    created_by=run.triggered_by,
                ))
                db.flush()
        except IntegrityError:
            pass
    return run


def finalize_case_run(db: Any, run: TestRun, summary_extra: dict[str, Any]) -> None:
    """向后兼容入口：统一委托至原子幂等收尾例程。"""
    finalize_case_run_atomic(db, run.id, summary_extra)


def _finish_if_complete(run_id: int, summary_extra: dict[str, Any]) -> str:
    """自动部分完成后：加行锁检查是否仍有待登记手工结果，仅当无待登记项时原子收尾。"""
    with SessionLocal() as db:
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


def execute_case_run_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        payload = dict(job.payload or {})
        project_id = job.project_id
        env = resolve_env_context(db, project_id, payload.get("environment_id"), {})
    run_id = int(payload["run_id"])
    manifest = payload.get("execution_manifest") or {}
    manifest_digest = str(manifest.get("manifest_digest") or payload.get("manifest_digest") or "")
    manifest_env = manifest.get("environment") or {"environment_id": payload.get("environment_id"), "base_url": env[0]}
    raw_targets = [t for t in (manifest.get("targets") or payload.get("targets") or []) if t.get("mode") == "auto"]
    groups = _groups(raw_targets)
    timeout = float(payload.get("timeout_seconds") or 15.0)
    parallel = payload.get("execution_mode") == "parallel"
    workers = max(1, min(int(payload.get("max_concurrency") or 1), len(groups) or 1)) if parallel else 1
    cancelled = False
    completed = 0
    progress_lock = threading.Lock()
    begin = time.monotonic()

    def _one(group: list[dict[str, Any]]) -> None:
        nonlocal cancelled, completed
        if cancelled or ctx.is_cancel_requested():
            cancelled = True
            _record_cancelled(run_id, group, manifest_digest)
        else:
            _execute_group(
                job_id, run_id, project_id, group, env, timeout,
                manifest_env=manifest_env, manifest_digest=manifest_digest,
            )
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
    status = _finish_if_complete(run_id, {
        **(payload.get("summary") or {}), "execution_mode": "parallel" if parallel else "serial",
        "max_concurrency": workers, "wall_clock_ms": int((time.monotonic() - begin) * 1000),
    })
    if cancelled:
        return JobExecutionOutcome(status="cancelled", error_message="用户取消运行")
    return JobExecutionOutcome(status="succeeded", result_summary={"run_id": run_id, "run_status": status})


execution_engine.register_handler(CASE_RUN_JOB_TYPE, execute_case_run_job)
