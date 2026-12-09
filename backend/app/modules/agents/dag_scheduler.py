"""SuperAgent 后台真实 ThreadPoolExecutor 并发 DAG 波次调度引擎。

核心不变量：
- 同波次独立就绪节点通过 ThreadPoolExecutor(max_workers=min(task.max_concurrency, quota.max_concurrent_jobs))
  真实并行执行，每线程独立 SessionLocal()，产生真实重叠的 started_at / finished_at；
- 父任务（superagent_parent）绝不占用 Worker 并发槽位；
- 每波次前强校验 Token/成本预算，超限立即熔断（BUDGET_EXCEEDED）；
- 每波次后自动触发独立 Reviewer 复审与返修上限控制。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.modules.agents.budget_ledger import merge_budget_ledger
from app.modules.agents.context_partition_ledger import (
    mark_partition_outcome,
    mark_partition_running,
    merge_partition_outputs,
    reconcile_partition_versions,
)
from app.modules.agents.event_store import emit_event
from app.modules.agents.review_barrier import has_unsettled_review
from app.modules.agents.reviewer_service import ReviewerService
from app.modules.agents.worker_executor import WorkerExecutor
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job

_SCHEDULER_LOCK = threading.RLock()
_ACTIVE_TASK_THREADS: dict[int, threading.Thread] = {}


def aggregate_task_usage(workers: list[SuperAgentWorkerRun]) -> dict[str, Any]:
    in_tok = sum(int((w.usage_json or {}).get("input_tokens", 0)) for w in workers)
    out_tok = sum(int((w.usage_json or {}).get("output_tokens", 0)) for w in workers)
    est_tok = sum(int((w.usage_json or {}).get("estimated_tokens", 0)) for w in workers)
    billed_vals = [
        float((w.usage_json or {})["actual_billed_cost_usd"])
        for w in workers
        if (w.usage_json or {}).get("actual_billed_cost_usd") is not None
    ]
    actual_billed = round(sum(billed_vals), 6) if billed_vals else None
    est_cost = round(sum(float((w.usage_json or {}).get("estimated_cost_usd", 0.0)) for w in workers), 6)
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "estimated_tokens": est_tok,
        "actual_billed_cost_usd": actual_billed,
        "actual_cost_usd": actual_billed if actual_billed is not None else 0.0,
        "estimated_cost_usd": est_cost,
    }


def _mark_blocked_downstream(db: Session, workers: list[SuperAgentWorkerRun]) -> None:
    failed_keys = {w.node_key for w in workers if w.phase in {"failed", "cancelled", "blocked_by_dependency"}}
    changed = True
    while changed:
        changed = False
        for w in workers:
            if w.phase in {"queued", "ready"} and any(dep in failed_keys for dep in (w.depends_on_keys or [])):
                w.phase, w.status = "blocked_by_dependency", "failed"
                w.status_reason = "前置依赖节点失败或取消，当前下游分支已阻塞"
                failed_keys.add(w.node_key)
                changed = True
    db.flush()


def _review_wave_artifacts(db: Session, task: SuperAgentTask, wave_results: list[dict[str, Any]]) -> bool:
    rework_triggered = False
    for res in wave_results:
        art_id = res.get("artifact_id")
        if not art_id:
            continue
        art = db.get(SuperAgentArtifact, art_id)
        if art is None or art.review_status != "pending":
            continue
        review_out = ReviewerService.review_artifact(db, task=task, artifact=art)
        if review_out.get("should_rework") and art.worker_run_id:
            worker = db.get(SuperAgentWorkerRun, art.worker_run_id)
            if worker is not None:
                task.rework_count += 1
                worker.attempt_no += 1
                worker.status, worker.phase = "queued", "queued"
                worker.input_json = {**(worker.input_json or {}), "review_feedback": review_out["report"]}
                rework_triggered = True
    db.commit()
    return rework_triggered


def _sync_wave_partition_start(
    db: Session, auth: AuthContext, task: SuperAgentTask, batch: list[SuperAgentWorkerRun]
) -> None:
    """波次下发前同步更新分片状态为 running，并复核分片内资产实时权限与版本。"""
    page_ctx = dict(task.page_context_json or {})
    p_state = page_ctx.get("partition_state")
    if not isinstance(p_state, dict) or not p_state.get("partitions"):
        return
    part_keys = {p.get("worker_node_key") for p in p_state["partitions"]}
    touched = False
    for worker in batch:
        if worker.node_key not in part_keys:
            continue
        reconcile_partition_versions(db, auth, task.project_id, p_state, worker.node_key)
        mark_partition_running(p_state, worker.node_key, attempt_no=worker.attempt_no)
        touched = True
    if touched:
        page_ctx["partition_state"] = p_state
        task.page_context_json = page_ctx
        flag_modified(task, "page_context_json")


def _sync_workers_partition_outcomes(
    task: SuperAgentTask, workers: list[SuperAgentWorkerRun], *, finalize: bool = False
) -> dict[str, Any] | None:
    """将已进入终态的分片 Worker 结果同步回逐资产状态账本；终局时执行确定性合并。"""
    page_ctx = dict(task.page_context_json or {})
    p_state = page_ctx.get("partition_state")
    if not isinstance(p_state, dict) or not p_state.get("partitions"):
        return None
    part_keys = {p.get("worker_node_key") for p in p_state["partitions"]}
    terminal_phases = {"completed", "failed", "cancelled", "blocked_by_dependency"}
    worker_outputs: dict[str, dict[str, Any]] = {}
    for w in workers:
        if w.node_key not in part_keys:
            continue
        if w.output_json:
            worker_outputs[w.node_key] = dict(w.output_json)
        if w.phase in terminal_phases:
            art_id = (w.output_json or {}).get("artifact_id")
            mark_partition_outcome(
                p_state,
                w.node_key,
                phase=w.phase,
                artifact_id=art_id if isinstance(art_id, int) else None,
                error_reason=w.status_reason or "",
            )
    merged = merge_partition_outputs(p_state, worker_outputs=worker_outputs) if finalize else None
    page_ctx["partition_state"] = p_state
    if merged is not None:
        page_ctx["partition_merge"] = merged
    task.page_context_json = page_ctx
    flag_modified(task, "page_context_json")
    return merged


def _finalize_dag_outcome(
    db: Session, task: SuperAgentTask, parent_job: Job | None, workers: list[SuperAgentWorkerRun]
) -> None:
    now = datetime.now(UTC)
    usage = merge_budget_ledger(aggregate_task_usage(workers), task.usage_json)
    task.usage_json = usage
    phases = {w.phase for w in workers}
    completed_cnt = sum(1 for w in workers if w.phase == "completed")

    if "waiting_input" in phases or "waiting_approval" in phases:
        task.phase = "waiting_input" if "waiting_input" in phases else "waiting_approval"
        task.status, task.status_reason = "waiting_approval", "存在待人工补充或审批的节点，其他已完成分支产物已保留"
        if parent_job is not None:
            parent_job.phase, parent_job.status, parent_job.usage_json = task.phase, "waiting_approval", usage
        db.commit()
        return

    if "paused" in phases or (parent_job and parent_job.pause_requested):
        task.phase, task.status, task.status_reason = "paused", "waiting_approval", "已在安全检查点暂停"
        if parent_job is not None:
            parent_job.phase, parent_job.status, parent_job.usage_json = "paused", "waiting_approval", usage
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="task.paused", payload={"task_id": task.id, "phase": "paused", "completed_nodes": completed_cnt, "total_nodes": len(workers)},
        )
        db.commit()
        return

    merged = _sync_workers_partition_outcomes(task, workers, finalize=True)
    if all(w.phase == "completed" for w in workers):
        task.phase, task.status, ev_name = "completed", "succeeded", "task.completed"
        task.status_reason = (
            merged["summary"]
            if (merged is not None and merged.get("incomplete_coverage"))
            else "全部 Worker 节点执行完成"
        )
    elif completed_cnt > 0:
        task.phase, task.status, ev_name = "partially_failed", "failed", "task.failed"
        task.status_reason = (
            merged["summary"]
            if merged is not None
            else f"部分分支失败（已完成 {completed_cnt}/{len(workers)}，已保留成功分支产物）"
        )
    else:
        task.phase, task.status, ev_name, task.status_reason = "failed", "failed", "task.failed", "任务执行失败"

    if parent_job is not None:
        parent_job.phase, parent_job.status, parent_job.progress = task.phase, task.status, 100
        parent_job.usage_json, parent_job.finished_at = usage, now
        parent_job.error_message = "" if task.status == "succeeded" else task.status_reason
    event_payload: dict[str, Any] = {
        "task_id": task.id,
        "plan_version": task.current_plan_version,
        "phase": task.phase,
        "status_reason": task.status_reason,
        "completed_nodes": completed_cnt,
        "total_nodes": len(workers),
    }
    if merged is not None:
        event_payload["partition_coverage"] = {
            "total_assets": merged["total_assets"],
            "analyzed_count": merged["analyzed_count"],
            "failed_count": merged["failed_count"],
            "stale_count": merged["stale_count"],
            "skipped_count": merged["skipped_count"],
            "coverage_ratio": merged["coverage_ratio"],
            "incomplete_coverage": merged["incomplete_coverage"],
            "merge_digest": merged["merge_digest"],
        }
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family=ev_name, payload=event_payload,
    )
    db.commit()


def _select_next_wave(db: Session, task_id: int, auth: AuthContext | None = None) -> tuple[list[int], int]:
    """扫描下一波次就绪节点与并发槽位；若任务应停止/收尾则返回空列表。"""
    task = db.get(SuperAgentTask, task_id)
    if task is None:
        return [], 0
    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    workers = list(
        db.scalars(
            select(SuperAgentWorkerRun)
            .where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)
            .order_by(SuperAgentWorkerRun.id.asc())
        ).all()
    )
    if parent_job and parent_job.cancel_requested:
        return [], 0
    if parent_job and parent_job.pause_requested:
        _finalize_dag_outcome(db, task, parent_job, workers)
        return [], 0

    _mark_blocked_downstream(db, workers)
    completed_keys = {w.node_key for w in workers if w.phase == "completed"}
    ready = [w for w in workers if w.phase in {"queued", "ready"} and all(d in completed_keys for d in (w.depends_on_keys or []))]
    if not ready:
        if has_unsettled_review(workers):
            db.commit()
            return [], 0
        _finalize_dag_outcome(db, task, parent_job, workers)
        return [], 0

    quota = execution_engine.get_or_default_quota(db, task.project_id)
    max_slots = max(1, min(int(task.max_concurrency or 3), int(quota.max_concurrent_jobs or 4)))
    batch = ready[:max_slots]
    for w in batch:
        w.phase = "ready"
    if auth is not None:
        _sync_wave_partition_start(db, auth, task, batch)
    db.commit()
    return [w.id for w in batch], max_slots


def _run_dag_loop(task_id: int, auth: AuthContext) -> None:
    try:
        with SessionLocal() as init_db:
            init_task = init_db.get(SuperAgentTask, task_id)
            worker_cnt = 0
            if init_task is not None:
                worker_cnt = len(
                    init_db.scalars(
                        select(SuperAgentWorkerRun.id).where(
                            SuperAgentWorkerRun.task_id == init_task.id,
                            SuperAgentWorkerRun.plan_version == init_task.current_plan_version,
                        )
                    ).all()
                )
        max_waves = min(512, max(64, worker_cnt * 4))
        for _ in range(max_waves):
            with SessionLocal() as db:
                batch_ids, max_slots = _select_next_wave(db, task_id, auth=auth)
            if not batch_ids:
                return
            wave_results: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=max_slots, thread_name_prefix=f"sa-t{task_id}") as pool:
                futures = [pool.submit(WorkerExecutor.execute_worker, wid, auth) for wid in batch_ids]
                for fut in as_completed(futures):
                    wave_results.append(fut.result())
            with SessionLocal() as db:
                task = db.get(SuperAgentTask, task_id)
                if task is not None:
                    _review_wave_artifacts(db, task, wave_results)
                    workers = list(
                        db.scalars(
                            select(SuperAgentWorkerRun).where(
                                SuperAgentWorkerRun.task_id == task.id,
                                SuperAgentWorkerRun.plan_version == task.current_plan_version,
                            )
                        ).all()
                    )
                    _sync_workers_partition_outcomes(task, workers, finalize=False)
                    db.commit()
    finally:
        with _SCHEDULER_LOCK:
            if _ACTIVE_TASK_THREADS.get(task_id) is threading.current_thread():
                _ACTIVE_TASK_THREADS.pop(task_id, None)


def launch_dag_scheduler(task_id: int, auth: AuthContext) -> None:
    """协作任务由独立调度器领取；测试夹具使用进程内调度。"""
    if settings.ENVIRONMENT != "test":
        return
    auth_copy = AuthContext(user_id=auth.user_id, username=auth.username, is_admin=auth.is_admin)
    with _SCHEDULER_LOCK:
        existing = _ACTIVE_TASK_THREADS.get(task_id)
        if existing is not None and existing.is_alive():
            return
        t = threading.Thread(target=_run_dag_loop, args=(task_id, auth_copy), name=f"sa-dag-{task_id}", daemon=True)
        _ACTIVE_TASK_THREADS[task_id] = t
        t.start()


def wait_all_tasks_idle(timeout: float = 15.0) -> None:
    """等待全部后台 SuperAgent 调度线程排空（供优雅停机与测试使用）。"""
    deadline = datetime.now(UTC).timestamp() + timeout
    while True:
        with _SCHEDULER_LOCK:
            alive = [t for t in _ACTIVE_TASK_THREADS.values() if t.is_alive()]
        if not alive or datetime.now(UTC).timestamp() >= deadline:
            return
        for t in alive:
            t.join(timeout=max(0.05, deadline - datetime.now(UTC).timestamp()))
