"""由独立调度器投递协作节点，Job 保留可恢复的 RQ 投递租约。"""
from __future__ import annotations

import logging
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from redis import Redis
from rq import Queue
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings  # noqa: F401 - 保留供测试 monkeypatch 兼容
from app.core.database import SessionLocal, engine
from app.core.deps import AuthContext
from app.modules.agents.dag_scheduler import (
    _finalize_dag_outcome,
    _mark_blocked_downstream,
)
from app.modules.agents.durable_planning import dispatch_durable_plan_jobs, dispatch_orphan_reviews
from app.modules.agents.event_store import emit_event
from app.modules.agents.review_barrier import has_unsettled_review, predecessor_ready
from app.modules.agents.worker_executor import WorkerExecutor
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.execution.dispatch_capacity import lock_capacity, reserved_count
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.rq_routes import AGENT_QUEUE as RQ_QUEUE_NAME
from app.modules.execution.rq_routes import QueueState, probe_claim, redis_client
from app.modules.system.models import User

logger = logging.getLogger(__name__)
_PROJECT_LOCK = 17420
_WORKER_LOCK = 17421


def _recover_expired_claim(db: Session, job: Job, worker: SuperAgentWorkerRun, now: datetime, states: dict[str, QueueState] | None) -> bool:
    if job.status != "running" or job.lease_expires_at is None or job.lease_expires_at > now:
        return False
    if not db.scalar(select(func.pg_try_advisory_xact_lock(_WORKER_LOCK, job.id))):
        return False
    if states is not None and states.get(job.worker_id, QueueState.UNKNOWN) in {QueueState.ACTIVE, QueueState.UNKNOWN}:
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


def _ready_workers(db: Session, task: SuperAgentTask, states: dict[str, QueueState] | None) -> list[tuple[SuperAgentWorkerRun, Job]]:
    now = datetime.now(UTC)
    rows = db.execute(select(SuperAgentWorkerRun, Job).join(Job, Job.id == SuperAgentWorkerRun.job_id).where(
        SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.plan_version == task.current_plan_version,
    ).order_by(SuperAgentWorkerRun.id)).all()
    workers = [worker for worker, _ in rows]
    parent = db.get(Job, task.parent_job_id)
    for worker, job in rows:
        _recover_expired_claim(db, job, worker, now, states)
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

    quota = execution_engine.get_or_default_quota(db, task.project_id)
    db.flush()
    project_running = reserved_count(db, task.project_id)
    reserved = reserved_count(db)
    slots = max(0, min(task.max_concurrency - active, quota.max_concurrent_jobs - project_running,
                       execution_engine.max_workers - reserved))
    return ready[:slots]


def _reserve_dispatch(task_id: int, queue: Queue | None = None) -> list[tuple[int, str, int]]:
    with SessionLocal() as db:
        states = None
        if queue is not None:
            keys = db.scalars(select(Job.worker_id).join(SuperAgentWorkerRun, Job.id == SuperAgentWorkerRun.job_id)
                              .where(SuperAgentWorkerRun.task_id == task_id, Job.status == "running",
                                     Job.lease_expires_at <= datetime.now(UTC))).all()
            states = {key: probe_claim(queue.connection, key) for key in keys}
        if not lock_capacity(db):
            return []
        task = db.get(SuperAgentTask, task_id)
        if task is None or not db.scalar(select(func.pg_try_advisory_xact_lock(_PROJECT_LOCK, task.project_id))):
            return []
        db.refresh(task, with_for_update={"key_share": True})
        if task.phase not in {"running", "pause_requested"}:
            return []
        claims = []
        for worker, job in _ready_workers(db, task, states):
            job.worker_id = f"sa-{job.id}-{uuid.uuid4().hex}"
            job.status, job.phase = "running", "dispatched"
            job.lease_expires_at = datetime.now(UTC) + timedelta(seconds=60)
            worker.status, worker.phase = "queued", "ready"
            claims.append((job.id, job.worker_id, job.timeout_seconds))
        db.commit()
        return claims


def _interleave_by_project(rows: list[tuple[int, int]]) -> list[int]:
    """同页内按项目轮转交错重排任务，避免单个项目垄断全局并发槽。"""
    buckets: dict[int, deque[int]] = defaultdict(deque)
    project_order: list[int] = []
    for task_id, project_id in rows:
        if project_id not in buckets:
            project_order.append(project_id)
        buckets[project_id].append(task_id)
    ordered: list[int] = []
    active_projects = deque(project_order)
    while active_projects:
        pid = active_projects.popleft()
        ordered.append(buckets[pid].popleft())
        if buckets[pid]:
            active_projects.append(pid)
    return ordered


def _task_page(redis: Redis) -> list[int]:
    """每轮冻结上界并加短锁推进游标，持续追加的新任务留给下一轮，页内按项目轮转公平调度。"""
    key = f"atp:workspace:cursor:{RQ_QUEUE_NAME}"
    lock_key = f"atp:workspace:cursor_lock:{RQ_QUEUE_NAME}"
    token = uuid.uuid4().hex
    if not redis.set(lock_key, token, nx=True, ex=5):
        return []
    try:
        cursor, ceiling = (int(value or 0) for value in redis.hmget(key, "cursor", "ceiling"))
        with SessionLocal() as db:
            if not ceiling:
                ceiling = db.scalar(select(func.max(SuperAgentTask.id))) or 0
            rows = list(db.execute(select(SuperAgentTask.id, SuperAgentTask.project_id).where(
                SuperAgentTask.id > cursor, SuperAgentTask.id <= ceiling,
                SuperAgentTask.phase.in_(["running", "pause_requested"]),
                SuperAgentTask.current_plan_version > 0,
            ).order_by(SuperAgentTask.id).limit(200)).all())
        if len(rows) == 200 and rows[-1][0] < ceiling:
            redis.hset(key, mapping={"cursor": rows[-1][0], "ceiling": ceiling})
            redis.expire(key, 86400)
        else:
            redis.delete(key)
        return _interleave_by_project([(int(tid), int(pid)) for tid, pid in rows])
    finally:
        if redis.get(lock_key) in {token, token.encode()}:
            redis.delete(lock_key)


def collect_workspace_scheduling_metrics(db: Session) -> dict[str, Any]:
    """统计协作调度滞后与排队指标，区分 queued / dispatched / running 状态。"""
    now = datetime.now(UTC)
    active_tasks = db.scalar(select(func.count()).select_from(SuperAgentTask).where(
        SuperAgentTask.phase.in_(["running", "pause_requested"]), SuperAgentTask.current_plan_version > 0,
    )) or 0
    queued_jobs = list(db.execute(select(Job.project_id, Job.created_at).where(
        Job.job_type == "superagent_worker", Job.status == "queued",
    )).all())
    dispatched = db.scalar(select(func.count()).select_from(Job).where(
        Job.job_type == "superagent_worker", Job.status == "running", Job.phase == "dispatched",
    )) or 0
    running = db.scalar(select(func.count()).select_from(Job).where(
        Job.job_type == "superagent_worker", Job.status == "running", Job.phase != "dispatched",
    )) or 0
    oldest_at = min((created for _, created in queued_jobs if created is not None), default=None)
    if oldest_at is not None and oldest_at.tzinfo is None:
        oldest_at = oldest_at.replace(tzinfo=UTC)
    return {
        "active_tasks": int(active_tasks),
        "queued_workers": len(queued_jobs),
        "dispatched_workers": int(dispatched),
        "running_workers": int(running),
        "projects_with_backlog": len({pid for pid, _ in queued_jobs}),
        "oldest_queued_seconds": max(0, int((now - oldest_at).total_seconds())) if oldest_at else 0,
    }


def dispatch_workspace_jobs() -> int:
    """统一巡检：先推进持久化规划与孤儿评审恢复，再为就绪 Worker 节点投递 RQ 租约作业。"""
    enqueued = 0
    try:
        with redis_client() as redis:
            queue = Queue(RQ_QUEUE_NAME, connection=redis)
            enqueued += dispatch_durable_plan_jobs(queue)
            enqueued += dispatch_orphan_reviews(queue)
            for task_id in _task_page(redis):
                for job_id, claim, timeout in _reserve_dispatch(task_id, queue):
                    try:
                        queue.enqueue(execute_workspace_job, job_id, claim, job_id=claim, job_timeout=timeout + 120)
                    except Exception:  # noqa: BLE001
                        logger.exception("协作 Job %s 投递未确认，等待租约巡检", job_id)
                    else:
                        enqueued += 1
    except Exception:  # noqa: BLE001
        logger.warning("协作调度巡检未完成，保留租约等待下次核对")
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
    keys = db.scalars(rows.with_only_columns(Job.worker_id).select_from(SuperAgentWorkerRun).limit(200)).all()
    with redis_client() as redis:
        states = {key: probe_claim(redis, key) for key in keys}
    if db.scalar(select(func.pg_try_advisory_xact_lock(_PROJECT_LOCK, project_id))):
        for worker, job in db.execute(rows.limit(200).with_for_update(skip_locked=True)):
            if _recover_expired_claim(db, job, worker, datetime.now(UTC), states):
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
