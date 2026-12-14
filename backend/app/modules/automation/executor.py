"""原生本地流水线 DAG 异步执行器（注册至统一 ExecutionEngine，绝不阻塞 FastAPI 请求线程）。"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.database import SessionLocal
from app.modules.automation.dag import (
    ValidatedPipelineDAG,
    evaluate_step_condition,
    parse_pipeline_definition,
    validate_pipeline_dag,
)
from app.modules.automation.executor_snapshot import (
    PipelineJobSnapshot,
    fail_checkout,
    load_job_snapshot,
)
from app.modules.automation.git_checkout import resolve_pipeline_run_checkout
from app.modules.automation.models import PipelineRun
from app.modules.automation.preflight import prepare_cached_venv_env
from app.modules.automation.reporters import ParsedTestCaseResult
from app.modules.automation.result_archiver import archive_pipeline_execution
from app.modules.automation.step_executor import (
    StepRuntimeEnv,
    collect_step_reports,
    execute_single_step,
    mark_steps_skipped,
)
from app.modules.automation.workspace import cleanup_isolated_run_dir
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine

logger = logging.getLogger(__name__)

# 向后兼容别名
_mark_steps_skipped = mark_steps_skipped


@dataclass(slots=True)
class _DagRunState:
    step_statuses: dict[str, str] = field(default_factory=dict)
    step_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    step_isolation: dict[str, dict[str, str]] = field(default_factory=dict)
    step_log_paths: list[tuple[str, str]] = field(default_factory=list)
    parsed_cases: list[ParsedTestCaseResult] = field(default_factory=list)
    allure_results_dirs: list[Path] = field(default_factory=list)
    artifact_globs: list[str] = field(default_factory=list)
    any_failed: bool = False
    any_cancelled: bool = False
    any_timed_out: bool = False
    first_error: str = ""
    completed_steps: int = 0


def _filter_runnable_layer(
    layer: list[str],
    dag: ValidatedPipelineDAG,
    snap: PipelineJobSnapshot,
    state: _DagRunState,
) -> list[str]:
    runnable: list[str] = []
    for sid in layer:
        spec = dag.steps[sid]
        if snap.rerun_step_keys and sid not in snap.rerun_step_keys:
            state.step_statuses[sid] = "succeeded"
            state.completed_steps += 1
            continue
        dep_failed = any(state.step_statuses.get(d) in {"failed", "cancelled", "timed_out"} for d in spec.depends_on)
        render_ctx = {
            "params": snap.params,
            "env": snap.base_env,
            "steps": {k: {"outputs": v} for k, v in state.step_outputs.items()},
        }
        if not evaluate_step_condition(spec.condition, any_upstream_failed=dep_failed, context=render_ctx):
            mark_steps_skipped(snap.pipeline_run_id, [sid], f"不满足步骤执行条件（{spec.condition}）")
            state.step_statuses[sid] = "skipped"
            state.completed_steps += 1
            continue
        runnable.append(sid)
    return runnable


def _run_layer_steps(
    runnable: list[str],
    dag: ValidatedPipelineDAG,
    rt: StepRuntimeEnv,
    state: _DagRunState,
    ctx: ExecutionContext,
    hooks_lock: threading.Lock,
    active_cancel_hooks: list[Callable[[], None]],
) -> None:
    total_steps = max(1, len(dag.steps))
    with ThreadPoolExecutor(max_workers=min(len(runnable), 4)) as layer_pool:
        futures = [
            layer_pool.submit(
                execute_single_step,
                spec=dag.steps[sid],
                rt=rt,
                step_outputs=state.step_outputs,
                ctx=ctx,
                hooks_lock=hooks_lock,
                active_cancel_hooks=active_cancel_hooks,
            )
            for sid in runnable
        ]
        for fut in as_completed(futures):
            sid, res, step_cwd = fut.result()
            spec = dag.steps[sid]
            state.step_statuses[sid] = res.status
            state.step_outputs[sid] = res.output_vars
            state.step_isolation[sid] = {
                "isolation_mode": res.isolation_mode,
                "network_isolation_level": res.network_isolation_level,
                "network_isolation_note": res.network_isolation_note,
            }
            state.step_log_paths.append((sid, res.log_storage_path))
            state.completed_steps += 1
            progress = min(90, int(10 + (state.completed_steps / total_steps) * 80))
            ctx.emit_event(
                f"step.{res.status}",
                f"步骤 {spec.name} ({sid}) 结束：{res.status}（exit={res.exit_code}, {res.duration_ms}ms）",
                progress=progress,
                data={
                    "step_key": sid,
                    "exit_code": res.exit_code,
                    "duration_ms": res.duration_ms,
                    "isolation_mode": res.isolation_mode,
                    "network_isolation_level": res.network_isolation_level,
                },
            )
            collect_step_reports(spec, step_cwd, state.parsed_cases, state.allure_results_dirs, state.artifact_globs)
            if res.status == "cancelled":
                state.any_cancelled = True
                state.first_error = state.first_error or res.error_message
            elif res.status == "timed_out":
                state.any_timed_out = True
                if not spec.allow_failure:
                    state.any_failed = True
                    state.first_error = state.first_error or res.error_message
            elif res.status != "succeeded" and not spec.allow_failure:
                state.any_failed = True
                state.first_error = state.first_error or f"步骤 {sid} 执行失败：{res.error_message}"


def _derive_final_status(state: _DagRunState) -> str:
    if state.any_cancelled:
        return "cancelled"
    if state.any_timed_out and state.any_failed:
        return "timed_out"
    if state.any_failed:
        return "failed"
    return "succeeded"


def _run_dag_layers(
    dag: ValidatedPipelineDAG,
    snap: PipelineJobSnapshot,
    rt: StepRuntimeEnv,
    state: _DagRunState,
    ctx: ExecutionContext,
) -> None:
    active_cancel_hooks: list[Callable[[], None]] = []
    hooks_lock = threading.Lock()

    def _cancel_all_steps() -> None:
        with hooks_lock:
            hooks = list(active_cancel_hooks)
        for hook in hooks:
            try:
                hook()
            except Exception:  # noqa: BLE001
                pass

    ctx.register_cancel_hook(_cancel_all_steps)
    for layer in dag.layers:
        if ctx.is_cancel_requested():
            state.any_cancelled = True
            break
        if state.any_failed and snap.fail_fast:
            mark_steps_skipped(snap.pipeline_run_id, layer, "上游步骤失败且启用 fail_fast，跳过执行")
            for sid in layer:
                state.step_statuses[sid] = "skipped"
            continue
        runnable = _filter_runnable_layer(layer, dag, snap, state)
        if runnable:
            _run_layer_steps(runnable, dag, rt, state, ctx, hooks_lock, active_cancel_hooks)


def _prepare_runtime_env(snap: PipelineJobSnapshot, checkout: Any) -> StepRuntimeEnv:
    run_dir = checkout.run_dir
    with SessionLocal() as db:
        p_run = db.get(PipelineRun, snap.pipeline_run_id)
        if p_run:
            p_run.workspace_run_dir = str(run_dir)
            p_run.branch = checkout.branch
            p_run.resolved_commit_sha = checkout.resolved_commit_sha
            db.commit()
    venv_env = prepare_cached_venv_env(run_dir, snap.runtime_cfg)
    merged_base_env = {
        **snap.base_env,
        **venv_env,
        "ATP_PIPELINE_ID": str(snap.pipeline_id),
        "ATP_GIT_BRANCH": checkout.branch,
        "ATP_GIT_COMMIT_SHA": checkout.resolved_commit_sha,
    }
    return StepRuntimeEnv(
        project_id=snap.project_id,
        pipeline_run_id=snap.pipeline_run_id,
        test_run_id=snap.test_run_id,
        run_dir=run_dir,
        params=snap.params,
        base_env=merged_base_env,
        secret_env=snap.secret_env,
        runtime_cfg=snap.runtime_cfg,
        network_policy=str(snap.runtime_cfg.get("network_policy", "default")),
        max_cpu_seconds=snap.max_cpu_seconds,
        max_memory_mb=snap.max_memory_mb,
    )


def execute_pipeline_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """统一执行引擎回调：在后台 Worker 中真实检出代码、执行 DAG、发布 Allure 报告并投递通知。"""
    t0 = time.monotonic()
    snap, err = load_job_snapshot(ctx)
    if snap is None:
        return JobExecutionOutcome(status="failed", error_message=err)

    steps = parse_pipeline_definition(
        definition_format=snap.definition_format,
        definition_yaml=snap.definition_yaml,
        definition_json=snap.definition_json,
    )
    dag = validate_pipeline_dag(steps)
    use_isolated = bool(snap.runtime_cfg.get("use_isolated_run_dir", True))
    try:
        checkout = resolve_pipeline_run_checkout(
            project_id=snap.project_id,
            run_id=snap.pipeline_run_id,
            source_root=snap.source_root,
            repo_url=snap.repo_url,
            branch=snap.branch,
            requested_commit_sha=snap.requested_commit_sha,
            auth=snap.git_auth,
            authorized_hosts=snap.authorized_git_hosts,
            use_isolated_copy=use_isolated,
        )
    except Exception as exc:  # noqa: BLE001
        err_msg = f"代码检出失败：{type(exc).__name__}"
        ctx.emit_event("pipeline.checkout_failed", err_msg, progress=5)
        return fail_checkout(ctx, snap, err_msg, max(1, int((time.monotonic() - t0) * 1000)))

    rt = _prepare_runtime_env(snap, checkout)
    ctx.emit_event(
        "pipeline.started",
        f"已完成检出（{checkout.branch}@{checkout.resolved_commit_sha[:8] or 'local'}），开始执行 {len(dag.steps)} 步骤",
        progress=5,
        data={"branch": checkout.branch, "commit_sha": checkout.resolved_commit_sha, "source_kind": checkout.source_kind},
    )
    state = _DagRunState(step_outputs=dict(snap.carried_outputs), artifact_globs=list(snap.project_artifact_globs))
    try:
        _run_dag_layers(dag, snap, rt, state, ctx)
        total_duration_ms = max(1, int((time.monotonic() - t0) * 1000))
        final_status = _derive_final_status(state)
        allure_art_id = archive_pipeline_execution(
            ctx=ctx,
            project_id=snap.project_id, pipeline_run_id=snap.pipeline_run_id, test_run_id=snap.test_run_id,
            triggered_by=snap.triggered_by, run_dir=checkout.run_dir, final_status=final_status,
            first_error=state.first_error, total_duration_ms=total_duration_ms,
            step_statuses=state.step_statuses, step_isolation_summary=state.step_isolation,
            step_log_paths=state.step_log_paths, parsed_cases=state.parsed_cases,
            allure_results_dirs=state.allure_results_dirs, artifact_globs=state.artifact_globs,
        )
        return JobExecutionOutcome(
            status=final_status,
            error_message=state.first_error,
            result_summary={
                "pipeline_run_id": snap.pipeline_run_id, "test_run_id": snap.test_run_id,
                "branch": checkout.branch, "resolved_commit_sha": checkout.resolved_commit_sha,
                "duration_ms": total_duration_ms, "step_statuses": state.step_statuses,
                "step_isolation": state.step_isolation, "allure_artifact_id": allure_art_id,
            },
        )
    finally:
        cleanup_isolated_run_dir(checkout.run_dir, snap.source_root or checkout.run_dir.parent)


# 向全局统一执行引擎注册原生流水线执行器与僵尸流水线收口钩子
from app.modules.automation.schedule_dispatcher import reconcile_orphan_pipeline_runs  # noqa: E402

execution_engine.register_handler("pipeline", execute_pipeline_job)
_ = reconcile_orphan_pipeline_runs
