"""SuperAgent 计划节点实例化、任务暂停/恢复/取消与单 Worker 精准控制服务。

人工 Inbox 响应与重启恢复已拆分至 task_recovery_service 并在本模块保持兼容导出。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.event_store import TERMINAL_TASK_PHASES, emit_event
from app.modules.agents.plan_validator import PlanNodeSpec, StructuredTaskPlan
from app.modules.agents.task_recovery_service import (
    recover_interrupted_tasks_state,
    submit_human_request_state,
)
from app.modules.agents.workspace_models import (
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
from app.modules.execution.models import Job

__all__ = [
    "_load_task_checked",
    "cancel_task_state",
    "control_worker_state",
    "materialize_plan_workers",
    "pause_task_state",
    "recover_interrupted_tasks_state",
    "resume_task_state",
    "submit_human_request_state",
]


def _load_task_checked(db: Session, auth: AuthContext, project_id: int, task_id: int, *, min_role: str = "viewer") -> SuperAgentTask:
    _, role = require_project_role(db, auth, project_id, min_role=min_role)
    task = db.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task_id, SuperAgentTask.project_id == project_id))
    if task is None:
        raise AppError(404, "TASK_NOT_FOUND", "协作任务不存在")
    if role != "owner" and not auth.is_admin and task.created_by != auth.user_id:
        raise AppError(404, "TASK_NOT_FOUND", "协作任务不存在")
    return task


def _spawn_worker_for_node(
    db: Session, *, task: SuperAgentTask, plan_rev: SuperAgentPlanRevision, node: PlanNodeSpec, user_id: int
) -> SuperAgentWorkerRun:
    existing = db.scalar(
        select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.task_id == task.id,
            SuperAgentWorkerRun.plan_version == plan_rev.version_no,
            SuperAgentWorkerRun.node_key == node.node_key,
        )
    )
    if existing is not None:
        return existing

    idem_key = f"sa-worker:{task.id}:v{plan_rev.version_no}:{node.node_key}"[:120]
    child_job = db.scalar(select(Job).where(Job.idempotency_key == idem_key, Job.project_id == task.project_id))
    if child_job is None:
        child_job = Job(
            organization_id=task.organization_id,
            project_id=task.project_id,
            parent_job_id=task.parent_job_id,
            root_job_id=task.parent_job_id,
            job_type="superagent_worker",
            status="queued",
            phase="queued",
            role_name=node.role_template,
            is_idempotent=node.is_idempotent,
            max_retries=node.max_retries if node.is_idempotent else 0,
            timeout_seconds=node.timeout_seconds,
            idempotency_key=idem_key,
            payload={
                "task_id": task.id,
                "node_key": node.node_key,
                "plan_version": plan_rev.version_no,
                "correlation_id": task.correlation_id or "",
            },
            triggered_by=user_id,
        )
        db.add(child_job)
        db.flush()

    node_inputs = dict(node.inputs)
    if node.produces_artifact_type:
        node_inputs.setdefault("produces_artifact_type", node.produces_artifact_type)
    worker = SuperAgentWorkerRun(
        task_id=task.id,
        project_id=task.project_id,
        plan_version=plan_rev.version_no,
        node_key=node.node_key,
        role_template=node.role_template,
        title=node.title,
        job_id=child_job.id,
        status="queued",
        phase="queued",
        depends_on_keys=list(node.depends_on),
        input_json=node_inputs,
        output_schema_name=node.output_schema,
        max_retries=node.max_retries if node.is_idempotent else 0,
        token_budget=node.token_budget,
        timeout_seconds=node.timeout_seconds,
        correlation_id=task.correlation_id or "",
    )
    db.add(worker)
    db.flush()
    emit_event(
        db,
        project_id=task.project_id,
        task_id=task.id,
        session_id=task.session_id,
        worker_run_id=worker.id,
        job_id=child_job.id,
        event_family="worker.queued",
        payload={
            "worker_run_id": worker.id,
            "node_key": worker.node_key,
            "role_template": worker.role_template,
            "plan_version": plan_rev.version_no,
        },
    )
    return worker


def materialize_plan_workers(
    db: Session, *, task: SuperAgentTask, plan_rev: SuperAgentPlanRevision, plan: StructuredTaskPlan, user_id: int,
    previous_version: int | None = None,
) -> list[SuperAgentWorkerRun]:
    """按结构化计划节点实例化单层 SuperAgentWorkerRun（不覆写已运行或已完成的既有节点）。"""
    existing_rows = list(
        db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == (previous_version or task.current_plan_version))).all()
    )
    existing_by_key = {w.node_key: w for w in existing_rows}
    result: list[SuperAgentWorkerRun] = []

    for node in plan.nodes:
        prev = existing_by_key.get(node.node_key)
        if prev is not None and (prev.status != "queued" or prev.phase not in {"queued", "ready"}):
            prev.plan_version = plan_rev.version_no
            result.append(prev)
        elif prev is not None:
            prev.plan_version = plan_rev.version_no
            prev.title, prev.role_template = node.title, node.role_template
            prev.depends_on_keys = list(node.depends_on)
            prev.input_json = {**node.inputs, **({"produces_artifact_type": node.produces_artifact_type} if node.produces_artifact_type else {})}
            prev.token_budget, prev.timeout_seconds = node.token_budget, node.timeout_seconds
            prev.max_retries = node.max_retries if node.is_idempotent else 0
            result.append(prev)
        else:
            result.append(_spawn_worker_for_node(db, task=task, plan_rev=plan_rev, node=node, user_id=user_id))

    new_keys = {n.node_key for n in plan.nodes}
    for key, old_w in existing_by_key.items():
        if key not in new_keys and old_w.status == "queued":
            old_w.status, old_w.phase = "cancelled", "cancelled"
            if old_w.job_id and (job := db.get(Job, old_w.job_id)):
                job.status, job.phase = "cancelled", "cancelled"
                job.finished_at = datetime.now(UTC)
            old_w.status_reason = f"已在计划 v{plan_rev.version_no} 中移除"
    return result


def pause_task_state(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
    """诚实暂停任务：先置 pause_requested 并发事件，仅在检查点确认无运行中 Worker 后转入 paused。"""
    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    if task.phase in TERMINAL_TASK_PHASES:
        raise AppError(409, "TASK_ALREADY_TERMINAL", f"任务已处于终态（{task.phase}），无法暂停")
    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    if parent_job is not None:
        parent_job.pause_requested, parent_job.phase = True, "pause_requested"
    task.phase, task.status_reason = "pause_requested", "已请求暂停，等待运行中的 Worker 到达安全检查点"
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.pause_requested", payload={"task_id": task.id, "phase": "pause_requested", "status_reason": task.status_reason},
    )

    workers = list(db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all())
    running_cnt = 0
    for w in workers:
        if w.phase in {"running", "queued", "ready"} and w.job_id:
            cj = db.get(Job, w.job_id)
            if cj is not None:
                cj.pause_requested = True
        if w.phase == "running":
            running_cnt += 1

    if running_cnt == 0:
        for w in workers:
            if w.phase in {"queued", "ready"}:
                w.phase, w.status, w.status_reason = "paused", "waiting_approval", "任务已安全暂停"
                emit_event(
                    db, project_id=project_id, task_id=task.id, session_id=task.session_id, worker_run_id=w.id, job_id=w.job_id,
                    event_family="worker.paused", payload={"worker_run_id": w.id, "node_key": w.node_key, "phase": "paused"},
                )
        task.phase, task.status, task.status_reason = "paused", "waiting_approval", "所有节点已在安全检查点停驻"
        if parent_job is not None:
            parent_job.phase, parent_job.status = "paused", "waiting_approval"
        emit_event(
            db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
            event_family="task.paused", payload={"task_id": task.id, "phase": "paused", "status_reason": task.status_reason},
        )
    db.commit()
    db.refresh(task)
    return task


def resume_task_state(db: Session, auth: AuthContext, project_id: int, task_id: int) -> tuple[SuperAgentTask, bool]:
    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    if task.phase in TERMINAL_TASK_PHASES:
        raise AppError(409, "TASK_ALREADY_TERMINAL", f"任务已处于终态（{task.phase}），无法恢复")
    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    if parent_job is not None:
        parent_job.pause_requested, parent_job.status, parent_job.phase = False, "running", "running"
    for w in db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all():
        if w.job_id:
            cj = db.get(Job, w.job_id)
            if cj is not None:
                cj.pause_requested = False
                if w.phase in {"paused", "pause_requested"}:
                    cj.status, cj.phase = "queued", "queued"
        if w.phase in {"paused", "pause_requested"}:
            w.status, w.phase, w.status_reason = "queued", "queued", ""
    task.phase, task.status, task.status_reason = "running", "running", "已恢复调度"
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.resumed", payload={"task_id": task.id, "phase": "running"},
    )
    db.commit()
    db.refresh(task)
    return task, True


def cancel_task_state(db: Session, auth: AuthContext, project_id: int, task_id: int) -> SuperAgentTask:
    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    now = datetime.now(UTC)
    parent_job = db.get(Job, task.parent_job_id) if task.parent_job_id else None
    if parent_job is not None:
        parent_job.cancel_requested, parent_job.status, parent_job.phase, parent_job.finished_at = True, "cancelled", "cancelled", now
    for w in db.scalars(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version)).all():
        if w.phase not in {"completed", "failed", "cancelled"}:
            w.status, w.phase, w.status_reason, w.finished_at = "cancelled", "cancelled", "任务已取消（已完成的兄弟产物保留）", now
            if w.job_id:
                cj = db.get(Job, w.job_id)
                if cj is not None:
                    cj.cancel_requested, cj.status, cj.phase, cj.finished_at = True, "cancelled", "cancelled", now
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, worker_run_id=w.id, job_id=w.job_id,
                event_family="worker.cancelled", payload={"worker_run_id": w.id, "node_key": w.node_key},
            )
    task.phase, task.status, task.status_reason = "cancelled", "cancelled", f"用户 {auth.username} 取消任务"
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=task.session_id, job_id=task.parent_job_id,
        event_family="task.cancelled", payload={"task_id": task.id, "phase": "cancelled", "status_reason": task.status_reason},
    )
    db.commit()
    db.refresh(task)
    return task


def _retry_single_worker(db: Session, project_id: int, task: SuperAgentTask, worker: SuperAgentWorkerRun, job: Job | None) -> None:
    if worker.phase == "completed":
        raise AppError(409, "WORKER_ALREADY_COMPLETED", "已成功的 Worker 无需重试")
    worker.attempt_no += 1
    worker.status, worker.phase, worker.status_reason, worker.finished_at = "queued", "queued", "人工触发单节点隔离重试", None
    if job is not None:
        job.attempt_no, job.status, job.phase = worker.attempt_no, "queued", "queued"
        job.cancel_requested, job.pause_requested, job.error_message, job.finished_at = False, False, "", None
    for dw in db.scalars(
        select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.task_id == task.id,
            SuperAgentWorkerRun.plan_version == task.current_plan_version,
            SuperAgentWorkerRun.phase == "blocked_by_dependency",
        )
    ).all():
        dw.status, dw.phase, dw.status_reason = "queued", "queued", ""
    task.phase, task.status = "running", "running"
    task.status_reason = f"单节点重试 {worker.node_key} (attempt #{worker.attempt_no})"
    emit_event(
        db, project_id=project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="worker.retrying",
        payload={"worker_run_id": worker.id, "node_key": worker.node_key, "attempt_no": worker.attempt_no, "decision": "manual_retry"},
    )


def control_worker_state(
    db: Session, auth: AuthContext, project_id: int, task_id: int, worker_id: int, *, action: str
) -> tuple[SuperAgentWorkerRun, bool]:
    """单 Worker 精准控制（pause / cancel / retry），重试仅影响失败节点并保留兄弟节点产出。"""
    task = _load_task_checked(db, auth, project_id, task_id, min_role="tester")
    worker = db.scalar(
        select(SuperAgentWorkerRun).where(
            SuperAgentWorkerRun.id == worker_id, SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.project_id == project_id
        )
    )
    if worker is None:
        raise AppError(404, "WORKER_NOT_FOUND", "Worker 运行实例不存在")
    job = db.get(Job, worker.job_id) if worker.job_id else None

    if action == "pause":
        if job is not None:
            job.pause_requested = True
        if worker.phase == "running":
            worker.phase = "pause_requested"
        else:
            worker.phase, worker.status = "paused", "waiting_approval"
            emit_event(
                db, project_id=project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
                event_family="worker.paused", payload={"worker_run_id": worker.id, "node_key": worker.node_key, "phase": "paused"},
            )
        db.commit()
        db.refresh(worker)
        return worker, False

    if action == "cancel":
        worker.status, worker.phase, worker.status_reason, worker.finished_at = "cancelled", "cancelled", f"用户 {auth.username} 取消节点", datetime.now(UTC)
        if job is not None:
            job.cancel_requested, job.status, job.phase = True, "cancelled", "cancelled"
        emit_event(
            db, project_id=project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
            event_family="worker.cancelled", payload={"worker_run_id": worker.id, "node_key": worker.node_key},
        )
        db.commit()
        db.refresh(worker)
        return worker, False

    if action == "retry":
        _retry_single_worker(db, project_id, task, worker, job)
        db.commit()
        db.refresh(worker)
        return worker, True

    raise AppError(400, "INVALID_WORKER_ACTION", f"不支持的 Worker 控制动作：{action}")
