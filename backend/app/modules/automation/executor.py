"""原生本地流水线 DAG 异步执行器（注册至统一 ExecutionEngine，绝不阻塞 FastAPI 请求线程）。"""
from __future__ import annotations

import json
import logging
import mimetypes
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.core.crypto import decrypt_secret
from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.dag import (
    evaluate_step_condition,
    parse_pipeline_definition,
    render_template,
    validate_pipeline_dag,
)
from app.modules.automation.models import LocalProject, Pipeline, PipelineRun, PipelineStepRun
from app.modules.automation.reporters import (
    ParsedTestCaseResult,
    generate_real_allure_report,
    parse_allure_results_dir,
    parse_junit_xml_file,
)
from app.modules.automation.runner import (
    StepExecutionResult,
    build_sanitized_env,
    collect_workspace_artifacts,
    run_local_command,
)
from app.modules.automation.workspace import (
    cleanup_isolated_run_dir,
    prepare_isolated_run_dir,
    validate_authorized_path,
    validate_subpath_within_workspace,
)
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report

logger = logging.getLogger(__name__)


def _load_secret_env(local_project: LocalProject | None) -> dict[str, str]:
    if local_project is None or not local_project.secret_env_encrypted:
        return {}
    try:
        raw = decrypt_secret(local_project.secret_env_encrypted)
        data = json.loads(raw)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def execute_pipeline_job(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
    """统一执行引擎回调：在后台 Worker 线程中真实执行本地流水线 DAG。"""
    t0 = time.monotonic()
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return JobExecutionOutcome(status="failed", error_message="任务不存在")

        pipeline_run_id = int((job.payload or {}).get("pipeline_run_id") or 0)
        p_run = db.get(PipelineRun, pipeline_run_id)
        if p_run is None:
            return JobExecutionOutcome(status="failed", error_message="流水线执行记录不存在")

        pipeline = db.get(Pipeline, p_run.pipeline_id)
        if pipeline is None:
            return JobExecutionOutcome(status="failed", error_message="流水线定义不存在")

        local_proj = db.get(LocalProject, p_run.local_project_id) if p_run.local_project_id else None
        if local_proj is None:
            return JobExecutionOutcome(status="failed", error_message="流水线未绑定授权本地项目工作区")

        quota = execution_engine.get_or_default_quota(db, job.project_id)
        max_cpu_seconds = quota.max_cpu_seconds
        max_memory_mb = quota.max_memory_mb

        definition_format = str((job.payload or {}).get("definition_format") or pipeline.definition_format)
        definition_yaml = str((job.payload or {}).get("definition_yaml") or pipeline.definition_yaml)
        definition_json = (job.payload or {}).get("definition_json") or pipeline.definition_json
        rerun_step_keys = set((job.payload or {}).get("rerun_step_keys") or [])
        carried_outputs: dict[str, dict[str, Any]] = dict((job.payload or {}).get("carried_outputs") or {})
        fail_fast = bool(pipeline.fail_fast)
        project_id = job.project_id
        test_run_id = p_run.test_run_id
        triggered_by = p_run.triggered_by
        params = dict(p_run.params_json or {})
        base_env = {str(k): str(v) for k, v in (local_proj.env_vars or {}).items()}
        secret_env = _load_secret_env(local_proj)
        runtime_cfg = dict(local_proj.runtime_config or {})
        project_artifact_globs = list(local_proj.artifact_globs or [])
        source_root = validate_authorized_path(local_proj.root_path, must_exist=True)

        p_run.status = "running"
        p_run.started_at = datetime.now(UTC)
        db.commit()

    # 解析并验证 DAG
    steps = parse_pipeline_definition(
        definition_format=definition_format,
        definition_yaml=definition_yaml,
        definition_json=definition_json,
    )
    dag = validate_pipeline_dag(steps)

    use_isolated = bool(runtime_cfg.get("use_isolated_run_dir", True))
    network_policy = str(runtime_cfg.get("network_policy", "default"))
    run_dir = prepare_isolated_run_dir(source_root, run_id=pipeline_run_id, use_isolated_copy=use_isolated)

    with SessionLocal() as db:
        p_run = db.get(PipelineRun, pipeline_run_id)
        if p_run:
            p_run.workspace_run_dir = str(run_dir)
            db.commit()

    ctx.emit_event("pipeline.started", f"开始在本地目录 {run_dir} 执行流水线（{len(dag.steps)} 步骤）", progress=5)

    step_statuses: dict[str, str] = {}
    step_outputs: dict[str, dict[str, Any]] = dict(carried_outputs)
    step_log_paths: list[tuple[str, str]] = []
    parsed_cases: list[ParsedTestCaseResult] = []
    allure_results_dirs: list[Path] = []
    artifact_globs: list[str] = list(project_artifact_globs)

    active_cancel_hooks: list[Any] = []
    hooks_lock = threading.Lock()

    def _cancel_all_steps() -> None:
        with hooks_lock:
            hooks = list(active_cancel_hooks)
        for h in hooks:
            try:
                h()
            except Exception:  # noqa: BLE001
                pass

    ctx.register_cancel_hook(_cancel_all_steps)

    any_failed = False
    any_cancelled = False
    any_timed_out = False
    first_error = ""
    completed_steps = 0
    total_steps = max(1, len(dag.steps))

    try:
        for layer in dag.layers:
            if ctx.is_cancel_requested():
                any_cancelled = True
                break
            if any_failed and fail_fast:
                # 标记未执行的后续步骤为 skipped
                _mark_steps_skipped(pipeline_run_id, layer, "上游步骤失败且启用 fail_fast，跳过执行")
                for sid in layer:
                    step_statuses[sid] = "skipped"
                continue

            # 同层多步骤真实并发执行
            runnable_in_layer: list[str] = []
            for sid in layer:
                spec = dag.steps[sid]
                if rerun_step_keys and sid not in rerun_step_keys:
                    step_statuses[sid] = "succeeded"
                    completed_steps += 1
                    continue

                dep_failed = any(step_statuses.get(d) in {"failed", "cancelled", "timed_out"} for d in spec.depends_on)
                render_ctx = {"params": params, "env": base_env, "steps": {k: {"outputs": v} for k, v in step_outputs.items()}}
                should_run = evaluate_step_condition(spec.condition, any_upstream_failed=dep_failed, context=render_ctx)
                if not should_run:
                    _mark_steps_skipped(pipeline_run_id, [sid], f"不满足步骤执行条件（{spec.condition}）")
                    step_statuses[sid] = "skipped"
                    completed_steps += 1
                    continue
                runnable_in_layer.append(sid)

            if not runnable_in_layer:
                continue

            def _exec_single_step(sid: str) -> tuple[str, StepExecutionResult, Path]:
                spec = dag.steps[sid]
                render_ctx = {
                    "params": params,
                    "env": base_env,
                    "steps": {k: {"outputs": v} for k, v in step_outputs.items()},
                }
                rendered_cmd: str | list[str]
                if isinstance(spec.command, list):
                    rendered_cmd = [render_template(part, render_ctx) for part in spec.command]
                else:
                    rendered_cmd = render_template(spec.command, render_ctx)

                step_env_extra = {k: render_template(v, render_ctx) for k, v in (spec.env or {}).items()}
                step_env_extra["ATP_PIPELINE_RUN_ID"] = str(pipeline_run_id)
                step_env_extra["ATP_STEP_ID"] = sid
                env, secret_values = build_sanitized_env(
                    base_env=base_env,
                    extra_env=step_env_extra,
                    secret_env=secret_env,
                    network_policy=network_policy,
                )

                step_timeout = spec.timeout_seconds or ctx.timeout_seconds
                max_attempts = 1 + max(0, spec.retries)
                last_res: StepExecutionResult | None = None

                with SessionLocal() as db:
                    srow = db.scalar(
                        select(PipelineStepRun).where(
                            PipelineStepRun.pipeline_run_id == pipeline_run_id,
                            PipelineStepRun.step_key == sid,
                        )
                    )
                    if srow:
                        srow.status = "running"
                        srow.command = " ".join(rendered_cmd) if isinstance(rendered_cmd, list) else rendered_cmd
                        srow.started_at = datetime.now(UTC)
                        db.commit()

                ctx.emit_event("step.started", f"开始执行步骤 {spec.name} ({sid})", data={"step_key": sid})

                for attempt in range(max_attempts):
                    def _on_pid(pid_val: int) -> None:
                        ctx.heartbeat(pid=pid_val)
                        with SessionLocal() as db:
                            srow = db.scalar(
                                select(PipelineStepRun).where(
                                    PipelineStepRun.pipeline_run_id == pipeline_run_id,
                                    PipelineStepRun.step_key == sid,
                                )
                            )
                            if srow:
                                srow.pid = pid_val
                                db.commit()

                    def _register_step_hook(hook: Callable[[], None]) -> None:
                        with hooks_lock:
                            active_cancel_hooks.append(hook)

                    last_res = run_local_command(
                        command=rendered_cmd,
                        workspace_root=run_dir,
                        working_subpath=spec.working_dir,
                        env=env,
                        secret_values=secret_values,
                        project_id=project_id,
                        run_id=pipeline_run_id,
                        step_key=sid,
                        timeout_seconds=step_timeout,
                        max_cpu_seconds=max_cpu_seconds,
                        max_memory_mb=max_memory_mb,
                        is_cancelled=ctx.is_cancel_requested,
                        on_pid=_on_pid,
                        on_heartbeat=lambda: ctx.heartbeat(),
                        register_cancel_hook=_register_step_hook,
                    )
                    if last_res.status in {"succeeded", "cancelled"} or attempt == max_attempts - 1:
                        break
                    ctx.emit_event("step.retrying", f"步骤 {sid} 重试（第 {attempt + 1} 次）", data={"step_key": sid})

                assert last_res is not None
                with SessionLocal() as db:
                    log_art = ExecutionService.register_existing_artifact(
                        db,
                        project_id=project_id,
                        run_id=test_run_id,
                        kind="log",
                        name=f"step_{sid}.log",
                        storage_path=last_res.log_storage_path,
                        size_bytes=last_res.log_size_bytes,
                        sha256=last_res.log_sha256,
                        content_type="text/plain; charset=utf-8",
                    )
                    srow = db.scalar(
                        select(PipelineStepRun).where(
                            PipelineStepRun.pipeline_run_id == pipeline_run_id,
                            PipelineStepRun.step_key == sid,
                        )
                    )
                    if srow:
                        srow.status = last_res.status
                        srow.exit_code = last_res.exit_code
                        srow.pid = last_res.pid
                        srow.duration_ms = last_res.duration_ms
                        srow.log_storage_path = last_res.log_storage_path
                        srow.log_artifact_id = log_art.id
                        srow.output_vars = last_res.output_vars
                        srow.error_message = last_res.error_message
                        srow.finished_at = last_res.finished_at
                    db.commit()

                step_cwd = validate_subpath_within_workspace(run_dir, spec.working_dir)
                return sid, last_res, step_cwd

            with ThreadPoolExecutor(max_workers=min(len(runnable_in_layer), 4)) as layer_pool:
                futures = [layer_pool.submit(_exec_single_step, sid) for sid in runnable_in_layer]
                for fut in as_completed(futures):
                    sid, res, step_cwd = fut.result()
                    spec = dag.steps[sid]
                    step_statuses[sid] = res.status
                    step_outputs[sid] = res.output_vars
                    step_log_paths.append((sid, res.log_storage_path))
                    completed_steps += 1
                    progress = min(90, int(10 + (completed_steps / total_steps) * 80))
                    ctx.emit_event(
                        f"step.{res.status}",
                        f"步骤 {spec.name} ({sid}) 结束：{res.status}（exit={res.exit_code}, {res.duration_ms}ms）",
                        progress=progress,
                        data={"step_key": sid, "exit_code": res.exit_code, "duration_ms": res.duration_ms},
                    )

                    # 采集本步骤产生的真实测试结果（JUnit XML / Allure Results）
                    for jxml in spec.junit_xml_paths:
                        jpath = validate_subpath_within_workspace(step_cwd, jxml)
                        parsed_cases.extend(parse_junit_xml_file(jpath))
                    if spec.allure_results_dir:
                        adir = validate_subpath_within_workspace(step_cwd, spec.allure_results_dir)
                        if adir.exists() and adir.is_dir():
                            allure_results_dirs.append(adir)
                            if not spec.junit_xml_paths:
                                parsed_cases.extend(parse_allure_results_dir(adir))
                    artifact_globs.extend(spec.artifact_globs)

                    if res.status == "cancelled":
                        any_cancelled = True
                        first_error = first_error or res.error_message
                    elif res.status == "timed_out":
                        any_timed_out = True
                        if not spec.allow_failure:
                            any_failed = True
                            first_error = first_error or res.error_message
                    elif res.status != "succeeded" and not spec.allow_failure:
                        any_failed = True
                        first_error = first_error or f"步骤 {sid} 执行失败：{res.error_message}"

        # 汇总真实日志、产物、测试结果与真实 Allure CLI 报告
        total_duration_ms = max(1, int((time.monotonic() - t0) * 1000))
        final_status = (
            "cancelled"
            if any_cancelled
            else "timed_out"
            if any_timed_out and any_failed
            else "failed"
            if any_failed
            else "succeeded"
        )

        with SessionLocal() as db:
            p_run = db.get(PipelineRun, pipeline_run_id)
            t_run = db.get(TestRun, test_run_id)
            assert p_run is not None and t_run is not None

            # 1. 合并所有步骤的真实日志作为流水线总日志产物
            combined_parts: list[str] = []
            for sid, rel_p in step_log_paths:
                abs_p = resolve_artifact_path(rel_p)
                if abs_p.exists():
                    combined_parts.append(f"===== STEP: {sid} =====\n" + abs_p.read_text(encoding="utf-8", errors="replace"))
            combined_bytes = ("\n".join(combined_parts) or "无输出日志\n").encode("utf-8")
            combined_log_art = ExecutionService.save_artifact(
                db,
                project_id=project_id,
                run_id=test_run_id,
                kind="log",
                filename=f"pipeline_run_{pipeline_run_id}.log",
                content=combined_bytes,
                content_type="text/plain; charset=utf-8",
            )
            p_run.log_artifact_id = combined_log_art.id

            # 2. 写入真实测试结果明细（优先真实 JUnit/Allure 用例，无测试报告文件时按步骤真实结果入库）
            if parsed_cases:
                for tc in parsed_cases:
                    ExecutionService.add_result(
                        db,
                        run=t_run,
                        case_title=tc.case_title,
                        status=tc.status,
                        duration_ms=tc.duration_ms,
                        actual_result=tc.actual_result,
                        error_message=tc.error_message,
                        metrics_json=tc.metrics_json or {},
                    )
            else:
                step_rows = db.scalars(
                    select(PipelineStepRun)
                    .where(PipelineStepRun.pipeline_run_id == pipeline_run_id)
                    .order_by(PipelineStepRun.id.asc())
                ).all()
                for srow in step_rows:
                    mapped = "passed" if srow.status == "succeeded" else "skipped" if srow.status == "skipped" else "failed"
                    ExecutionService.add_result(
                        db,
                        run=t_run,
                        case_title=f"步骤: {srow.name} ({srow.step_key})",
                        status=mapped,
                        duration_ms=srow.duration_ms,
                        error_message=srow.error_message,
                        metrics_json={"exit_code": srow.exit_code, "step_status": srow.status},
                    )

            # 3. 采集工作区构建产物
            collected_files = collect_workspace_artifacts(run_dir, artifact_globs)
            collected_artifact_ids: list[int] = []
            for fpath in collected_files:
                ctype = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
                art = ExecutionService.save_artifact(
                    db,
                    project_id=project_id,
                    run_id=test_run_id,
                    kind="attachment",
                    filename=fpath.name,
                    content=fpath.read_bytes(),
                    content_type=ctype,
                )
                collected_artifact_ids.append(art.id)

            # 4. 若存在真实 Allure Results，则调用真实 Allure CLI 生成静态报告（绝不伪造）
            allure_art_id: int | None = None
            allure_meta: dict[str, Any] = {}
            for adir in allure_results_dirs:
                if list(adir.glob("*-result.json")):
                    bundle = generate_real_allure_report(
                        results_dir=adir,
                        project_id=project_id,
                        run_id=test_run_id,
                    )
                    allure_art = ExecutionService.register_existing_artifact(
                        db,
                        project_id=project_id,
                        run_id=test_run_id,
                        kind="allure",
                        name="index.html",
                        storage_path=bundle.index_rel_path,
                        size_bytes=bundle.size_bytes,
                        sha256=bundle.sha256,
                        content_type="text/html; charset=utf-8",
                    )
                    allure_art_id = allure_art.id
                    allure_meta = {
                        "allure_artifact_id": allure_art.id,
                        "allure_report_dir": bundle.report_dir_rel_path,
                        "allure_file_count": bundle.file_count,
                        "allure_cli_version": bundle.allure_version,
                    }
                    break

            p_run.allure_artifact_id = allure_art_id
            run_status = "passed" if final_status == "succeeded" else "cancelled" if final_status == "cancelled" else "failed"
            ExecutionService.finalize_run(
                db,
                t_run,
                override_status=run_status,
                override_duration_ms=total_duration_ms,
                summary_extra={
                    "pipeline_run_id": pipeline_run_id,
                    "log_artifact_id": combined_log_art.id,
                    "collected_artifact_ids": collected_artifact_ids,
                    "step_statuses": step_statuses,
                    **allure_meta,
                },
            )

            report = Report(
                project_id=project_id,
                run_id=test_run_id,
                report_type="pipeline",
                title=f"本地流水线报告：{t_run.name}",
                summary_json=t_run.summary_json,
                allure_artifact_id=allure_art_id,
                created_by=triggered_by,
            )
            db.add(report)
            db.flush()

            p_run.report_id = report.id
            p_run.status = final_status
            p_run.duration_ms = total_duration_ms
            p_run.error_message = first_error
            p_run.finished_at = datetime.now(UTC)
            db.commit()

        return JobExecutionOutcome(
            status=final_status,
            error_message=first_error,
            result_summary={
                "pipeline_run_id": pipeline_run_id,
                "test_run_id": test_run_id,
                "duration_ms": total_duration_ms,
                "step_statuses": step_statuses,
                "allure_artifact_id": allure_art_id,
            },
        )
    finally:
        cleanup_isolated_run_dir(run_dir, source_root)


def _mark_steps_skipped(pipeline_run_id: int, step_keys: list[str], reason: str) -> None:
    with SessionLocal() as db:
        rows = db.scalars(
            select(PipelineStepRun).where(
                PipelineStepRun.pipeline_run_id == pipeline_run_id,
                PipelineStepRun.step_key.in_(step_keys),
            )
        ).all()
        now = datetime.now(UTC)
        for r in rows:
            if r.status == "queued":
                r.status = "skipped"
                r.error_message = reason
                r.finished_at = now
        db.commit()


# 向全局统一执行引擎注册原生流水线执行器
execution_engine.register_handler("pipeline", execute_pipeline_job)
