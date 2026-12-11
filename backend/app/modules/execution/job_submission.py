"""任务提交、配额校验、审批与取消持久化逻辑。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.execution.models import (
    TERMINAL_JOB_STATUSES,
    Job,
    JobEvent,
    ProjectExecutionQuota,
)


def get_or_default_quota(db: Session, project_id: int) -> ProjectExecutionQuota:
    """读取项目执行配额，未配置时返回安全默认值。"""
    quota = db.scalar(select(ProjectExecutionQuota).where(ProjectExecutionQuota.project_id == project_id))
    if quota is not None:
        return quota
    return ProjectExecutionQuota(
        project_id=project_id,
        max_concurrent_jobs=4,
        max_daily_jobs=500,
        max_timeout_seconds=3600,
        max_memory_mb=2048,
        max_cpu_seconds=1800,
    )


def record_job_event(
    db: Session,
    *,
    job_id: int,
    project_id: int,
    event_type: str,
    message: str = "",
    progress: int | None = None,
    data: dict[str, Any] | None = None,
) -> JobEvent:
    """记录任务生命周期事件流。"""
    ev = JobEvent(
        job_id=job_id,
        project_id=project_id,
        event_type=event_type,
        message=message,
        progress=progress,
        data_json=data or {},
    )
    db.add(ev)
    db.flush()
    return ev


def _check_daily_quota(db: Session, project_id: int, quota: ProjectExecutionQuota) -> None:
    today_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    today_count = (
        db.scalar(
            select(func.count())
            .select_from(Job)
            .where(Job.project_id == project_id, Job.created_at >= today_start)
        )
        or 0
    )
    if today_count >= quota.max_daily_jobs:
        raise AppError(429, "PROJECT_QUOTA_EXCEEDED", f"项目今日任务数已达上限（{quota.max_daily_jobs}）")


def _validate_dependencies(db: Session, project_id: int, dep_ids: list[int]) -> None:
    if not dep_ids:
        return
    found_ids = set(db.scalars(select(Job.id).where(Job.id.in_(dep_ids), Job.project_id == project_id)).all())
    missing = [d for d in dep_ids if d not in found_ids]
    if missing:
        raise AppError(400, "INVALID_JOB_DEPENDENCY", f"前置依赖任务不存在：{missing}")


def submit_job_record(
    db: Session,
    *,
    org_id: int,
    project_id: int,
    job_type: str,
    user_id: int | None,
    payload: dict[str, Any] | None = None,
    priority: int = 50,
    concurrency_key: str = "",
    depends_on_job_ids: list[int] | None = None,
    idempotency_key: str | None = None,
    is_idempotent: bool = True,
    max_retries: int = 0,
    timeout_seconds: int = 300,
    lease_seconds: int = 60,
    require_approval: bool = False,
    commit: bool = True,
    initial_status: str | None = None,
) -> tuple[Job, bool]:
    """创建并持久化任务记录；返回 (job, deduplicated)。支持 commit=False 供调用方单事务补全 payload。"""
    if idempotency_key:
        existing = db.scalar(select(Job).where(Job.idempotency_key == idempotency_key))
        if existing is not None:
            return existing, True

    quota = get_or_default_quota(db, project_id)
    _check_daily_quota(db, project_id, quota)

    dep_ids = [int(i) for i in (depends_on_job_ids or [])]
    _validate_dependencies(db, project_id, dep_ids)

    safe_retries = max(0, max_retries) if is_idempotent else 0
    clamped_timeout = max(1, min(timeout_seconds, quota.max_timeout_seconds))
    resolved_status = initial_status or ("waiting_approval" if require_approval else "queued")

    job = Job(
        organization_id=org_id,
        project_id=project_id,
        job_type=job_type,
        status=resolved_status,
        priority=max(1, min(100, priority)),
        concurrency_key=concurrency_key.strip(),
        depends_on_job_ids=dep_ids,
        idempotency_key=idempotency_key,
        is_idempotent=is_idempotent,
        max_retries=safe_retries,
        timeout_seconds=clamped_timeout,
        lease_seconds=max(5, lease_seconds),
        require_approval=require_approval,
        approval_status="pending" if require_approval else "none",
        payload=payload or {},
        progress=0,
        triggered_by=user_id,
    )
    db.add(job)
    db.flush()
    record_job_event(
        db,
        job_id=job.id,
        project_id=project_id,
        event_type="job.waiting_approval" if require_approval else "job.queued",
        message="任务已提交，等待人工审批" if require_approval else "任务已入队等待调度",
        progress=0,
        data={"priority": job.priority, "depends_on": dep_ids, "is_idempotent": is_idempotent},
    )
    if commit:
        db.commit()
        db.refresh(job)
    return job, False


def decide_job_approval(
    db: Session,
    *,
    project_id: int,
    job_id: int,
    approver_id: int,
    decision: str,
    comment: str = "",
) -> tuple[Job, bool]:
    """审批 waiting_approval 状态的任务；返回 (job, should_dispatch)。"""
    job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
    if job.status != "waiting_approval":
        raise AppError(400, "JOB_NOT_WAITING_APPROVAL", f"当前任务状态为 {job.status}，无法审批")

    now = datetime.now(UTC)
    job.approved_by = approver_id
    job.approved_at = now
    job.approval_comment = comment

    if decision == "approve":
        job.approval_status = "approved"
        job.status = "queued"
        record_job_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.approved",
            message=f"人工审批通过：{comment or '允许执行'}",
            progress=0,
            data={"approver_id": approver_id},
        )
        db.commit()
        db.refresh(job)
        return job, True

    job.approval_status = "rejected"
    job.status = "cancelled"
    job.finished_at = now
    job.error_message = f"人工审批拒绝：{comment}" if comment else "人工审批拒绝"
    record_job_event(
        db,
        job_id=job.id,
        project_id=project_id,
        event_type="job.rejected",
        message=job.error_message,
        progress=100,
        data={"approver_id": approver_id},
    )
    db.commit()
    db.refresh(job)
    return job, False


def prepare_cancel_job(
    db: Session,
    *,
    project_id: int,
    job_id: int,
    reason: str,
) -> tuple[Job, bool]:
    """标记任务取消：若为 queued/waiting_approval 则直接终止，返回 (job, finished_immediately)。"""
    job = db.scalar(select(Job).where(Job.id == job_id, Job.project_id == project_id))
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "任务不存在")
    if job.status in TERMINAL_JOB_STATUSES:
        raise AppError(400, "JOB_ALREADY_FINISHED", "已结束的任务无法取消")

    now = datetime.now(UTC)
    job.cancel_requested = True
    if job.cancel_requested_at is None:
        job.cancel_requested_at = now
    if job.status in {"preparing", "queued", "retry_pending", "waiting_approval"}:
        job.status = "cancelled"
        job.next_retry_at = None
        job.finished_at = now
        job.error_message = reason
        record_job_event(
            db,
            job_id=job.id,
            project_id=project_id,
            event_type="job.cancelled",
            message=reason,
            progress=job.progress,
        )
        db.commit()
        db.refresh(job)
        return job, True

    record_job_event(
        db,
        job_id=job.id,
        project_id=project_id,
        event_type="job.cancel_requested",
        message=f"已发出真实取消指令：{reason}",
        progress=job.progress,
    )
    db.commit()
    return job, False


def mark_orphan_running_cancelled(db: Session, job: Job, *, reason: str) -> None:
    """无活跃本地钩子且非 RQ 远端任务时，直接落为 cancelled 终态。"""
    job.status = "cancelled"
    job.finished_at = datetime.now(UTC)
    job.error_message = reason
    record_job_event(
        db,
        job_id=job.id,
        project_id=job.project_id,
        event_type="job.cancelled",
        message=reason,
        progress=job.progress,
    )
    db.commit()
