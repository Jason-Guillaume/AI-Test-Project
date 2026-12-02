"""任务心跳续期、租约过期恢复、队列抢占与执行终态结算。"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.execution.engine_context import JobExecutionOutcome
from app.modules.execution.job_submission import get_or_default_quota, record_job_event
from app.modules.execution.models import Job
from app.modules.execution.rq_dispatcher import is_rq_job_active


def heartbeat_job_record(job_id: int, *, progress: int | None = None, pid: int | None = None) -> None:
    """更新运行中任务的心跳时间与租约过期时间。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "running":
            return
        now = datetime.now(UTC)
        job.heartbeat_at = now
        job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
        if progress is not None:
            job.progress = max(0, min(100, int(progress)))
        if pid is not None:
            job.pid = pid
        db.commit()


def _recover_single_stale_job(
    session: Session,
    job: Job,
    *,
    now: datetime,
    check_rq: bool,
) -> str | None:
    """处理单个租约过期任务，返回归类（cancelled / requeued / failed / None）。"""
    if job.cancel_requested:
        job.status = "cancelled"
        job.finished_at = now
        job.error_message = "Worker 失联且任务已被请求取消"
        record_job_event(
            session,
            job_id=job.id,
            project_id=job.project_id,
            event_type="job.recovered_cancelled",
            message=job.error_message,
        )
        return "cancelled"

    if job.is_idempotent and job.retry_count < job.max_retries:
        # 重试前校验 Redis RQ 任务状态，防止仍在队列中活跃的任务被重复入队
        if check_rq and is_rq_job_active(job.id):
            return None
        job.status = "queued"
        job.retry_count += 1
        job.worker_id = ""
        job.pid = None
        job.heartbeat_at = None
        job.lease_expires_at = None
        job.error_message = f"检测到执行租约过期，已自动恢复重入队（第 {job.retry_count} 次重试）"
        record_job_event(
            session,
            job_id=job.id,
            project_id=job.project_id,
            event_type="job.recovered_requeued",
            message=job.error_message,
            data={"retry_count": job.retry_count},
        )
        return "requeued"

    reason = (
        "任务非幂等，Worker 失联后禁止盲目自动重试"
        if not job.is_idempotent
        else f"Worker 失联且已达最大重试次数（{job.max_retries}）"
    )
    job.status = "failed"
    job.finished_at = now
    job.error_message = reason
    record_job_event(
        session,
        job_id=job.id,
        project_id=job.project_id,
        event_type="job.recovered_failed",
        message=reason,
    )
    return "failed"


def recover_stale_job_records(
    db: Session | None = None,
    *,
    check_rq: bool = False,
    project_id: int | None = None,
) -> dict[str, list[int]]:
    """扫描租约过期的 running 任务，按幂等策略安全恢复或标失败（指定 project_id 时严格租户隔离）。"""
    owns_session = db is None
    session = db or SessionLocal()
    buckets: dict[str, list[int]] = {"requeued": [], "failed": [], "cancelled": []}
    try:
        now = datetime.now(UTC)
        stmt = select(Job).where(
            Job.status == "running",
            Job.job_type != "superagent_worker",
            Job.lease_expires_at.is_not(None),
            Job.lease_expires_at < now,
        )
        if project_id is not None:
            stmt = stmt.where(Job.project_id == project_id)
        stale_jobs = session.scalars(stmt.with_for_update(skip_locked=True)).all()
        for job in stale_jobs:
            bucket = _recover_single_stale_job(session, job, now=now, check_rq=check_rq)
            if bucket is not None:
                buckets[bucket].append(job.id)
        session.commit()
    finally:
        if owns_session:
            session.close()
    return buckets


def check_job_dependencies(db: Session, job: Job) -> str:
    """检查任务前置依赖状态：ready / waiting / failed。"""
    dep_ids = job.depends_on_job_ids or []
    if not dep_ids:
        return "ready"
    deps = db.scalars(select(Job).where(Job.id.in_(dep_ids))).all()
    dep_map = {d.id: d for d in deps}
    for dep_id in dep_ids:
        dep = dep_map.get(dep_id)
        if dep is None or dep.status in {"failed", "cancelled", "timed_out"}:
            return "failed"
        if dep.status != "succeeded":
            return "waiting"
    return "ready"


def _has_concurrency_slot(db: Session, job: Job) -> bool:
    if job.job_type == "superagent_parent":
        return True
    quota = get_or_default_quota(db, job.project_id)
    project_running = (
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.project_id == job.project_id,
                Job.status == "running",
                Job.job_type != "superagent_parent",
            )
        )
        or 0
    )
    if project_running >= quota.max_concurrent_jobs:
        return False

    if not job.concurrency_key:
        return True
    key_running = (
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(
                Job.project_id == job.project_id,
                Job.concurrency_key == job.concurrency_key,
                Job.status == "running",
            )
        )
        or 0
    )
    return key_running == 0


def _claim_single_job(db: Session, job: Job, *, worker_id: str) -> None:
    now = datetime.now(UTC)
    job.status = "running"
    job.worker_id = worker_id
    job.started_at = now
    job.heartbeat_at = now
    job.lease_expires_at = now + timedelta(seconds=job.lease_seconds)
    record_job_event(
        db,
        job_id=job.id,
        project_id=job.project_id,
        event_type="job.started",
        message=f"Worker {worker_id} 开始执行任务",
        progress=job.progress,
        data={"worker_id": worker_id, "priority": job.priority},
    )


def claim_pending_jobs(
    *,
    worker_id: str,
    max_workers: int,
    has_handler_fn: Callable[[str], bool],
) -> list[int]:
    """扫描可运行队列：处理依赖失败级联、校验并发配额并原子抢占任务。"""
    claimed_ids: list[int] = []
    with SessionLocal() as db:
        global_running = db.scalar(select(func.count()).select_from(Job).where(Job.status == "running")) or 0
        candidates = db.scalars(
            select(Job)
            .where(Job.status == "queued")
            .order_by(Job.priority.desc(), Job.id.asc())
            .limit(50)
            .with_for_update(skip_locked=True)
        ).all()

        for job in candidates:
            if not has_handler_fn(job.job_type):
                continue
            dep_state = check_job_dependencies(db, job)
            if dep_state == "failed":
                job.status = "failed"
                job.finished_at = datetime.now(UTC)
                job.error_message = "前置依赖任务失败、取消或超时，级联终止当前任务"
                record_job_event(
                    db,
                    job_id=job.id,
                    project_id=job.project_id,
                    event_type="job.dependency_failed",
                    message=job.error_message,
                    data={"depends_on": job.depends_on_job_ids},
                )
                continue
            if dep_state == "waiting":
                continue
            if global_running >= max_workers:
                break
            if not _has_concurrency_slot(db, job):
                continue

            _claim_single_job(db, job, worker_id=worker_id)
            global_running += 1
            claimed_ids.append(job.id)

        db.commit()
    return claimed_ids


def finalize_job_outcome(job_id: int, outcome: JobExecutionOutcome) -> str:
    """持久化任务终态，或按幂等策略自动重入队。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return "missing"

        now = datetime.now(UTC)
        status_val = "cancelled" if (job.cancel_requested and outcome.status != "succeeded") else outcome.status

        if (
            status_val in {"failed", "timed_out"}
            and job.is_idempotent
            and not job.cancel_requested
            and job.retry_count < job.max_retries
        ):
            job.retry_count += 1
            job.status = "queued"
            job.worker_id = ""
            job.pid = None
            job.heartbeat_at = None
            job.lease_expires_at = None
            job.error_message = f"第 {job.retry_count} 次自动重试（上次原因：{outcome.error_message}）"
            record_job_event(
                db,
                job_id=job.id,
                project_id=job.project_id,
                event_type="job.retrying",
                message=job.error_message,
                progress=0,
                data={"retry_count": job.retry_count, "last_status": status_val},
            )
            db.commit()
            return "queued"

        job.status = status_val
        job.error_message = outcome.error_message
        if outcome.result_summary is not None:
            job.result_summary = outcome.result_summary
        job.progress = 100 if status_val == "succeeded" else job.progress
        job.finished_at = now
        job.lease_expires_at = None
        record_job_event(
            db,
            job_id=job.id,
            project_id=job.project_id,
            event_type=f"job.{status_val}",
            message=outcome.error_message or f"任务执行结束：{status_val}",
            progress=job.progress,
            data={"status": status_val, "result_summary": job.result_summary},
        )
        db.commit()
        return status_val
