"""用例直接运行的后台执行器：注册为统一执行引擎的 case_run 任务处理器（RQ 或本地工作线程执行）。

- 多条用例引用同一可执行资产时只执行一次，结果按用例分别记录并标注共享执行，避免重复外部副作用；
- 串行严格逐个执行；并行使用有界线程池，每个目标使用独立数据库会话，并记录开始/结束时间作为并行证据；
- 每个目标执行前检查取消请求，已取消的目标记录为 cancelled，绝不记为通过。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import Job, TestResult, TestRun
from app.modules.execution.service import ExecutionService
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
            "asset_type": t["asset_type"], "asset_id": t["asset_id"], "asset_revision": t["asset_revision"], **extra,
        },
        envelope,
    )


def _run_api(db: Any, project_id: int, t: dict[str, Any], env: tuple, timeout: float) -> tuple[str, int, str, str, list]:
    base_url, headers, base_vars = env
    api = db.scalar(select(ApiDefinition).where(
        ApiDefinition.id == t["asset_id"], ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)
    ))
    case = db.get(TestCase, t["case_id"])
    if api is None or case is None:
        return "error", 0, "", "关联接口或用例已不存在，未执行", []
    data = case.test_data if isinstance(case.test_data, dict) else {}
    ok, elapsed, log, err = execute_api_step(
        db, project_id=project_id, api=api, base_url=base_url, env_headers=headers,
        context_vars={**base_vars, **data}, assertions=case.assertions or [], extract_rules=[],
        body_override=data.get("body"), timeout_seconds=timeout, is_idempotent=case.is_idempotent, max_retries=0,
    )
    return ("passed" if ok else "failed"), elapsed, f"HTTP {log.get('status_code', '-')}", err, [log]


def _execute_group(job_id: int, run_id: int, project_id: int, group: list[dict[str, Any]], env: tuple, timeout: float) -> None:
    """在独立会话中执行一个唯一目标，并为引用它的每条用例写入结果。"""
    first = group[0]
    started = _now()
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        if run is None:
            return
        shared = [t["case_id"] for t in group[1:]]
        if first["asset_type"] == "scenario":
            sc = db.scalar(select(BusinessScenario).where(
                BusinessScenario.id == first["asset_id"], BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            ))
            if sc is None:
                status, ms, actual, err, logs = "error", 0, "", "关联业务场景已不存在，未执行", []
            else:
                ok, ms, err = ScenarioService.run_scenario_into_run(
                    db, project_id=project_id, sc=sc, run=run, base_url=env[0], env_headers=env[1], initial_vars=env[2],
                    timeout_seconds=timeout, case_id=first["case_id"], case_title=first["case_title"],
                    metrics_extra=_target_metrics(
                        first, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                        started_at=started, finished_at=_now(), shared_with_case_ids=shared,
                    ),
                )
                status, actual, logs = ("passed" if ok else "failed"), "", []
                db.commit()
                if not shared:
                    return
                group = group[1:]
        else:
            status, ms, actual, err, logs = _run_api(db, project_id, first, env, timeout)
        finished = _now()
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status=status, duration_ms=ms,
                actual_result=actual, error_message=err, step_logs=logs,
                metrics_json=_target_metrics(
                    t, project_id=project_id, run_id=run_id, environment_id=run.environment_id,
                    started_at=started, finished_at=finished,
                    shared_execution=len(group) > 1 or t is not first, job_id=job_id,
                ),
            )
        db.commit()


def _record_cancelled(run_id: int, group: list[dict[str, Any]]) -> None:
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        for t in group:
            ExecutionService.add_result(
                db, run=run, case_id=t["case_id"], case_title=t["case_title"], status="cancelled",
                actual_result="运行已取消，未执行",
                metrics_json=_target_metrics(
                    t, project_id=run.project_id, run_id=run_id, environment_id=run.environment_id
                ),
            )
        db.commit()


def _groups(targets: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for t in targets:
        grouped.setdefault(t.get("dedupe_key") or f"{t['asset_type']}:{t['asset_id']}:{t['case_id']}", []).append(t)
    return list(grouped.values())


def finalize_case_run(db: Any, run: TestRun, summary_extra: dict[str, Any]) -> None:
    """收尾运行并生成测试报告（与目录执行一致，报告汇总只统计最终结论）。"""
    ExecutionService.finalize_run(db, run, summary_extra=summary_extra)
    db.add(Report(project_id=run.project_id, run_id=run.id, report_type="case_run", title=f"测试报告：{run.name}",
                  summary_json={**run.summary_json, "total": run.total_count, "passed": run.passed_count, "failed": run.failed_count},
                  created_by=run.triggered_by))


def _finish_if_complete(run_id: int, summary_extra: dict[str, Any]) -> str:
    """自动部分完成后：没有待登记的手工结果才收尾运行，否则保持 running 等待手工登记。"""
    with SessionLocal() as db:
        run = db.get(TestRun, run_id)
        pending = db.scalar(select(TestResult.id).where(
            TestResult.run_id == run_id, TestResult.status == "unexecuted", TestResult.metrics_json["mode"].astext == "manual"
        ).limit(1))
        if pending is None:
            finalize_case_run(db, run, summary_extra)
        db.commit()
        return run.status


def execute_case_run_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        payload = dict(job.payload or {})
        project_id = job.project_id
        env = resolve_env_context(db, project_id, payload.get("environment_id"), {})
    run_id = int(payload["run_id"])
    groups = _groups(payload.get("targets") or [])
    timeout = float(payload.get("timeout_seconds") or 15.0)
    parallel = payload.get("execution_mode") == "parallel"
    workers = max(1, min(int(payload.get("max_concurrency") or 1), len(groups) or 1)) if parallel else 1
    cancelled = False
    begin = time.monotonic()

    def _one(index_group: tuple[int, list[dict[str, Any]]]) -> None:
        nonlocal cancelled
        index, group = index_group
        if cancelled or ctx.is_cancel_requested():
            cancelled = True
            _record_cancelled(run_id, group)
            return
        _execute_group(job_id, run_id, project_id, group, env, timeout)
        ctx.heartbeat(progress=int((index + 1) * 100 / max(len(groups), 1)))

    if workers == 1:
        for item in enumerate(groups):
            _one(item)
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"case-run-{run_id}") as pool:
            list(pool.map(_one, enumerate(groups)))
    status = _finish_if_complete(run_id, {
        **(payload.get("summary") or {}), "execution_mode": "parallel" if parallel else "serial",
        "max_concurrency": workers, "wall_clock_ms": int((time.monotonic() - begin) * 1000),
    })
    # 任务生命周期只反映执行基础设施状态；用例失败是测试结论，记录在 TestRun 而不是让任务失败重试
    if cancelled:
        return JobExecutionOutcome(status="cancelled", error_message="用户取消运行")
    return JobExecutionOutcome(status="succeeded", result_summary={"run_id": run_id, "run_status": status})


execution_engine.register_handler(CASE_RUN_JOB_TYPE, execute_case_run_job)
