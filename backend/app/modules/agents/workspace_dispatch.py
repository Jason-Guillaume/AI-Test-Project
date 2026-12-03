"""由独立调度器投递协作节点，Job 保留可恢复的 RQ 投递租约。"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from redis import Redis
from rq import Queue
from rq.exceptions import NoSuchJobError
from rq.job import Job as RedisJob
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.deps import AuthContext
from app.modules.agents.dag_scheduler import (
    _finalize_dag_outcome,
    _mark_blocked_downstream,
    aggregate_task_usage,
)
from app.modules.agents.durable_planning import dispatch_durable_plan_jobs, dispatch_orphan_reviews
from app.modules.agents.event_store import emit_event
from app.modules.agents.review_barrier import has_unsettled_review, predecessor_ready
from app.modules.agents.worker_executor import WorkerExecutor
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.rq_dispatcher import RQ_QUEUE_NAME
from app.modules.system.models import User

logger = logging.getLogger(__name__)
_PROJECT_LOCK = 17420
_WORKER_LOCK = 17421


def _recover_expired_claim(db: Session, job: Job, worker: SuperAgentWorkerRun, now: datetime, queue: Queue | None = None) -> bool:
    if job.status != "running" or job.lease_expires_at is None or job.lease_expires_at > now:
        return False
    if not db.scalar(select(func.pg_try_advisory_xact_lock(_WORKER_LOCK, job.id))):
        return False
    if job.phase == "dispatched" and queue is not None:
        try:
            status = RedisJob.fetch(job.worker_id, connection=queue.connection).get_status()
        except NoSuchJobError:
            status = None
        if status in {"queued", "started", "deferred", "scheduled"}:
            job.lease_expires_at = now + timedelta(seconds=60)
            return False
    if job.cancel_requested:
        job.status, job.phase, job.finished_at = "cancelled", "cancelled", now
        worker.status, worker.phase, worker.finished_at = "cancelled", "cancelled", now
        return False
    if job.phase == "dispatched" or (job.is_idempotent and job.retry_count < job.max_retries):
        if job.phase != "dispatched":
            job.retry_count += 1
            worker.attempt_no += 1
        job.attempt_no = worker.attempt_no
        job.phase, job.status, job.worker_id, job.lease_expires_at = "queued", "queued", "", None
        worker.phase, worker.status = "queued", "queued"
        return True
    reason = "执行租约已过期，试次已耗尽或需要人工核查"
    job.phase, job.status, job.finished_at, job.error_message = "failed", "failed", now, reason
    worker.phase, worker.status, worker.finished_at, worker.status_reason = "failed", "failed", now, reason
    emit_event(db, project_id=job.project_id, task_id=worker.task_id, worker_run_id=worker.id, job_id=job.id,
               event_family="worker.failed", payload={"reason": reason, "attempt_no": worker.attempt_no})
    return False


def _ready_workers(db: Session, task: SuperAgentTask, queue: Queue | None) -> list[tuple[SuperAgentWorkerRun, Job]]:
    now = datetime.now(UTC)
    rows = db.execute(select(SuperAgentWorkerRun, Job).join(Job, Job.id == SuperAgentWorkerRun.job_id).where(
        SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version,
    ).order_by(SuperAgentWorkerRun.id)).all()
    workers = [worker for worker, _ in rows]
    parent = db.get(Job, task.parent_job_id)
    for worker, job in rows:
        _recover_expired_claim(db, job, worker, now, queue)
        if worker.phase == "blocked_by_dependency":
            job.status, job.phase = "failed", "blocked_by_dependency"
        if job.status == "running" and parent and parent.pause_requested and job.phase == "dispatched":
            job.status, job.phase = "waiting_approval", "paused"
            worker.status, worker.phase = "waiting_approval", "paused"
    if not rows or (parent and parent.cancel_requested):
        return []
    _mark_blocked_downstream(db, workers)
    for worker, job in rows:
        if worker.phase == "blocked_by_dependency" and job.status == "queued":
            job.status, job.phase, job.finished_at = "failed", "blocked_by_dependency", now
    active = sum(job.status == "running" for _, job in rows)
    complete = {worker.node_key for worker, job in rows if predecessor_ready(worker, job)}
    ready = [(worker, job) for worker, job in rows if worker.phase in {"queued", "ready"}
             and job.status != "running" and set(worker.depends_on_keys) <= complete]
    if parent and parent.pause_requested:
        if not active:
            _finalize_dag_outcome(db, task, parent, workers)
        return []
    if not active and not ready:
        if has_unsettled_review(workers):
            return []
        _finalize_dag_outcome(db, task, parent, workers)
        return []

    usage = aggregate_task_usage(workers)
    planner = (task.effective_team_snapshot_json or {}).get("planning", {})
    tokens = usage["total_tokens"] + planner.get("input_tokens", 0) + planner.get("output_tokens", 0)
    if tokens >= task.token_budget or usage["actual_cost_usd"] + usage["estimated_cost_usd"] > task.cost_budget_usd:
        if not active:
            task.phase, task.status, task.status_reason = "failed", "failed", "BUDGET_EXCEEDED: 已停止派发"
            if parent:
                parent.phase, parent.status, parent.finished_at = "failed", "failed", now
            emit_event(db, project_id=task.project_id, task_id=task.id, job_id=task.parent_job_id,
                       event_family="task.failed", payload={"status_reason": task.status_reason})
        return []
    quota = execution_engine.get_or_default_quota(db, task.project_id)
    project_running = db.scalar(select(func.count()).select_from(Job).where(
        Job.project_id == task.project_id, Job.status == "running", Job.job_type != "superagent_parent",
    )) or 0
    slots = max(0, min(task.max_concurrency - active, quota.max_concurrent_jobs - project_running))
    return ready[:slots]


def _reserve_dispatch(task_id: int, queue: Queue | None = None) -> list[tuple[int, str, int]]:
    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        if task is None or not db.scalar(select(func.pg_try_advisory_xact_lock(_PROJECT_LOCK, task.project_id))):
            return []
        db.refresh(task, with_for_update={"key_share": True})
        if task.phase not in {"running", "pause_requested"}:
            return []
        claims = []
        for worker, job in _ready_workers(db, task, queue):
            job.worker_id = f"sa-{job.id}-{uuid.uuid4().hex}"
            job.status, job.phase = "running", "dispatched"
            job.lease_expires_at = datetime.now(UTC) + timedelta(seconds=60)
            worker.status, worker.phase = "queued", "ready"
            claims.append((job.id, job.worker_id, job.timeout_seconds))
        db.commit()
        return claims


def dispatch_workspace_jobs() -> int:
    """统一巡检：先推进持久化规划与孤儿评审恢复，再为就绪 Worker 节点投递 RQ 租约作业。"""
    enqueued = 0
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=3) as redis:
            queue = Queue(RQ_QUEUE_NAME, connection=redis)
            enqueued += dispatch_durable_plan_jobs(queue)
            enqueued += dispatch_orphan_reviews(queue)
            with SessionLocal() as db:
                task_ids = db.scalars(
                    select(SuperAgentTask.id)
                    .where(
                        SuperAgentTask.phase.in_(["running", "pause_requested"]),
                        SuperAgentTask.current_plan_version > 0,
                    )
                    .order_by(SuperAgentTask.id)
                    .limit(200)
                ).all()
            for task_id in task_ids:
                for job_id, claim, timeout in _reserve_dispatch(task_id, queue):
                    try:
                        queue.enqueue(execute_workspace_job, job_id, claim, job_id=claim, job_timeout=timeout + 120)
                    except Exception:  # noqa: BLE001
                        logger.exception("协作 Job %s 投递未确认，等待租约巡检", job_id)
                    else:
                        enqueued += 1
    except Exception:  # noqa: BLE001
        logger.exception("调度巡检连接 Redis 失败，降级执行数据库租约回收")
        with SessionLocal() as db:
            from app.modules.agents.durable_planning import recover_expired_plan_claims

            recover_expired_plan_claims(db, datetime.now(UTC))
            db.commit()
    return enqueued


def reconcile_project_workspace_jobs(db: Session, project_id: int, task_id: int | None) -> dict:
    """仅对当前项目的已过期试次进行人工发起的即时巡检。"""
    rows = select(SuperAgentWorkerRun, Job).join(Job, Job.id == SuperAgentWorkerRun.job_id).where(
        Job.project_id == project_id, Job.job_type == "superagent_worker", Job.status == "running",
        Job.lease_expires_at <= datetime.now(UTC),
    )
    if task_id is not None:
        rows = rows.where(SuperAgentWorkerRun.task_id == task_id)
    recovered, manual, tasks = [], [], set()
    if db.scalar(select(func.pg_try_advisory_xact_lock(_PROJECT_LOCK, project_id))):
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=3) as redis:
            queue = Queue(RQ_QUEUE_NAME, connection=redis)
            for worker, job in db.execute(rows.with_for_update(skip_locked=True)):
                if _recover_expired_claim(db, job, worker, datetime.now(UTC), queue):
                    recovered.append(worker.id)
                    tasks.add(worker.task_id)
                elif worker.phase == "failed":
                    manual.append({"worker_run_id": worker.id, "task_id": worker.task_id, "node_key": worker.node_key,
                                   "reason": worker.status_reason})
    db.commit()
    return {"project_id": project_id, "recovered_worker_ids": recovered, "manual_retry_required": manual,
            "tasks_to_schedule": sorted(tasks)}


def _get_dispatch(db: Session, job_id: int, claim: str) -> tuple[int, int, AuthContext] | None:
    job = db.get(Job, job_id)
    if job is None or job.worker_id != claim or job.phase != "dispatched" or job.status != "running":
        return None
    worker = db.scalar(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.job_id == job.id))
    if worker is None or worker.phase != "ready":
        return None
    task = db.get(SuperAgentTask, worker.task_id)
    user = db.get(User, task.created_by) if task else None
    if user is None or not user.is_active:
        job.status, job.phase = "failed", "failed"
        worker.status, worker.phase, worker.status_reason = "failed", "failed", "任务发起者已失效"
        db.commit()
        return None
    job.heartbeat_at = datetime.now(UTC)
    job.lease_expires_at = job.heartbeat_at + timedelta(seconds=job.timeout_seconds + 120)
    db.commit()
    return worker.id, worker.task_id, AuthContext(user_id=user.id, username=user.username, is_admin=user.is_admin)


def execute_workspace_job(job_id: int, claim: str) -> str:
    """在独立 RQ 进程内防重执行；先快速过滤过期租约，再以会话级咨询锁防止重复执行。"""
    with SessionLocal() as pre_db:
        pre_job = pre_db.get(Job, job_id)
        if pre_job is None or pre_job.worker_id != claim or pre_job.phase != "dispatched" or pre_job.status != "running":
            return "stale_claim"
    with engine.connect() as guard:
        if not guard.scalar(select(func.pg_try_advisory_lock(_WORKER_LOCK, job_id))):
            return "already_running"
        try:
            with SessionLocal() as db:
                dispatch = _get_dispatch(db, job_id, claim)
            if dispatch is None:
                return "stale_claim"
            worker_id, _task_id, auth = dispatch
            outcome = WorkerExecutor.execute_worker(worker_id, auth, claim_id=claim)
            return outcome["status"]
        finally:
            guard.execute(select(func.pg_advisory_unlock(_WORKER_LOCK, job_id)))
