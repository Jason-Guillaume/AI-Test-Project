"""RQ 正式队列分发与防重复入队校验模块。

安全与可靠性约束（Section 7.1）：
1. 正式环境（ENVIRONMENT != "test"）默认使用 rq 分发模式；测试环境默认 local_worker；
2. 正式环境 RQ 入队失败严禁静默降级到本地线程池，必须明确记录投递失败状态并抛出异常；
3. 入队与重试前均校验 Redis RQ 任务状态与 DB 状态，防止重复入队。
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.execution.job_submission import record_job_event
from app.modules.execution.models import Job

logger = logging.getLogger(__name__)

RQ_QUEUE_NAME = "atp_execution"
ACTIVE_RQ_STATUSES = frozenset({"queued", "started", "deferred", "scheduled"})


def is_test_environment() -> bool:
    """判断当前是否处于测试环境。"""
    env_val = getattr(settings, "ENVIRONMENT", getattr(settings, "environment", None))
    if not env_val:
        env_val = os.getenv("ENVIRONMENT", "development")
    return str(env_val).strip().lower() == "test"


def resolve_dispatch_mode() -> str:
    """解析执行引擎分发模式：正式环境默认 rq，测试环境默认 local_worker。"""
    explicit = os.getenv("EXECUTION_DISPATCH_MODE", "").strip().lower()
    if explicit in {"rq", "local_worker"}:
        return explicit
    return "local_worker" if is_test_environment() else "rq"


def rq_job_key(job_id: int) -> str:
    """生成任务在 RQ 中的唯一任务 ID。"""
    return f"atp-job-{job_id}"


def get_rq_job_status(job_id: int) -> str | None:
    """查询 Redis 中指定任务在 RQ 的当前状态；若不存在或无法查询返回 None。"""
    try:
        from redis import Redis
        from rq.exceptions import NoSuchJobError
        from rq.job import Job as RQJob

        conn = Redis.from_url(settings.REDIS_URL)
        rq_job = RQJob.fetch(rq_job_key(job_id), connection=conn)
        status = rq_job.get_status(refresh=True)
        return str(status) if status is not None else None
    except NoSuchJobError:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.debug("查询 RQ 任务 #%s 状态失败: %s", job_id, exc)
        return None


def is_rq_job_active(job_id: int) -> bool:
    """判断任务是否已在 RQ 队列中处于排队/执行/延迟状态，用于防止重复入队。"""
    status = get_rq_job_status(job_id)
    return status in ACTIVE_RQ_STATUSES


def _mark_enqueue_failed(job_id: int, reason: str) -> None:
    """在数据库中持久化 RQ 投递失败状态，防止任务长期停留在僵尸 running 状态。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None:
            return
        now = datetime.now(UTC)
        job.status = "failed"
        job.finished_at = now
        job.lease_expires_at = None
        job.error_message = reason
        record_job_event(
            db,
            job_id=job.id,
            project_id=job.project_id,
            event_type="job.enqueue_failed",
            message=reason,
            progress=job.progress,
            data={"dispatch_mode": "rq", "queue": RQ_QUEUE_NAME},
        )
        db.commit()


def enqueue_rq_job(entry_func: Callable[[int], str], job_id: int, *, timeout_seconds: int = 3600) -> bool:
    """将已抢占的任务入队至 RQ；若已存在活跃 RQ 任务则跳过，若入队失败则明确落库失败并抛异常。"""
    # 1. 入队前先校验 DB 状态，避免非 running 任务被重复投递
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "running":
            logger.info("跳过 RQ 入队：任务 #%s 当前状态非 running", job_id)
            return False
        effective_timeout = max(60, int(job.timeout_seconds or timeout_seconds) + 60)

    # 2. 入队前校验 Redis RQ 状态，防止重复入队
    existing_status = get_rq_job_status(job_id)
    if existing_status in ACTIVE_RQ_STATUSES:
        logger.warning("任务 #%s 已存在于 RQ（status=%s），跳过重复入队", job_id, existing_status)
        return False

    # 3. 正式向 RQ 入队；失败时严禁静默降级到本地线程池
    try:
        from redis import Redis
        from rq import Queue

        conn = Redis.from_url(settings.REDIS_URL)
        queue = Queue(RQ_QUEUE_NAME, connection=conn)
        queue.enqueue(
            entry_func,
            job_id,
            job_id=rq_job_key(job_id),
            job_timeout=effective_timeout,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        reason = f"RQ 队列投递失败（严禁降级本地线程池）：{exc}"
        logger.error("任务 #%s %s", job_id, reason)
        _mark_enqueue_failed(job_id, reason)
        raise AppError(503, "RQ_ENQUEUE_FAILED", reason) from exc


def try_stop_rq_job(job_id: int) -> None:
    """尝试向 RQ Worker 发送任务停止指令。"""
    try:
        from redis import Redis
        from rq.command import send_stop_job_command

        conn = Redis.from_url(settings.REDIS_URL)
        send_stop_job_command(conn, rq_job_key(job_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("发送 RQ 停止指令失败（job_id=%s）: %s", job_id, exc)
