"""普通执行作业和协作节点共用的并发配额与预留锁。"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.execution.job_submission import get_or_default_quota
from app.modules.execution.models import Job


def lock_capacity(db: Session) -> bool:
    """同一事务内串行核对运行量与写入预留，提交后立即释放。"""
    return bool(db.scalar(select(func.pg_try_advisory_xact_lock(17424))))


def reserved_count(db: Session, project_id: int | None = None) -> int:
    stmt = select(func.count()).select_from(Job).where(Job.status == "running", Job.job_type != "superagent_parent")
    if project_id is not None:
        stmt = stmt.where(Job.project_id == project_id)
    return db.scalar(stmt) or 0


def has_concurrency_slot(db: Session, job: Job) -> bool:
    if job.job_type == "superagent_parent":
        return True
    quota = get_or_default_quota(db, job.project_id)
    project_running = reserved_count(db, job.project_id)
    if project_running >= quota.max_concurrent_jobs:
        return False
    if not job.concurrency_key:
        return True
    key_running = db.scalar(
        select(func.count()).select_from(Job).where(
            Job.project_id == job.project_id, Job.concurrency_key == job.concurrency_key, Job.status == "running",
        )
    ) or 0
    return key_running == 0
