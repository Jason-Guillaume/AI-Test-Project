"""RQ 正式队列分发、按尝试次解耦防重与协作式取消标记模块。

安全与可靠性约束：
1. 正式环境（ENVIRONMENT != "test"）默认使用 rq 分发模式；测试环境默认 local_worker；
2. 每次重试按 (job_id, attempt_no) 生成唯一 RQ Job ID，彻底消除旧 Job 未退出时的防重自死锁；
3. 防重跳过或入队失败时必须显式回滚 DB 状态，严禁留下僵尸 running 任务；
4. 取消指令通过 DB cancel_requested_at + Redis 取消标记协作通知 Worker，超过宽限期再由兜底逻辑强杀。
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.execution.job_submission import record_job_event
from app.modules.execution.models import Job

logger = logging.getLogger(__name__)

RQ_QUEUE_NAME = "atp_execution"
ACTIVE_RQ_STATUSES = frozenset({"queued", "started", "deferred", "scheduled"})
_CANCEL_FLAG_PREFIX = "atp:job:cancel:"
_ENQUEUE_LOCK_PREFIX = "atp:rq:enqueue_lock:"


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


def resolve_retry_delay_seconds() -> int:
    """解析自动重试延迟秒数（正式环境默认 3 秒，测试环境默认 0 秒）。"""
    raw = os.getenv("EXECUTION_RETRY_DELAY_SECONDS", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return 0 if is_test_environment() else 3


def rq_job_key(job_id: int, attempt_no: int | None = None) -> str:
    """生成任务在 RQ 中的唯一任务 ID（按 attempt_no 解耦，避免重试复用旧 ID）。"""
    if attempt_no is not None and attempt_no > 0:
        return f"atp-job-{job_id}-attempt-{attempt_no}"
    return f"atp-job-{job_id}"


def _resolve_job_attempt_no(job_id: int, attempt_no: int | None) -> int | None:
    if attempt_no is not None and attempt_no > 0:
        return attempt_no
    try:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            if job is not None and job.attempt_no and job.attempt_no > 0:
                return int(job.attempt_no)
    except Exception:  # noqa: BLE001
        pass
    return None


def set_redis_cancel_flag(job_id: int, *, ttl_seconds: int = 3600) -> bool:
    """向 Redis 写入任务协作取消标记，供远端 Worker 轮询快速感知。"""
    try:
        from redis import Redis

        conn = Redis.from_url(settings.REDIS_URL)
        return bool(conn.set(f"{_CANCEL_FLAG_PREFIX}{job_id}", "1", ex=max(60, ttl_seconds)))
    except Exception as exc:  # noqa: BLE001
        logger.debug("写入 Redis 取消标记失败（job_id=%s）: %s", job_id, exc)
        return False


def is_redis_cancel_flagged(job_id: int) -> bool:
    """查询 Redis 中是否存在该任务的协作取消标记。"""
    if is_test_environment() and resolve_dispatch_mode() != "rq":
        return False
    try:
        from redis import Redis

        conn = Redis.from_url(settings.REDIS_URL)
        return bool(conn.exists(f"{_CANCEL_FLAG_PREFIX}{job_id}"))
    except Exception:  # noqa: BLE001
        return False


def clear_redis_cancel_flag(job_id: int) -> None:
    """清理任务取消标记。"""
    if is_test_environment() and resolve_dispatch_mode() != "rq":
        return
    try:
        from redis import Redis

        conn = Redis.from_url(settings.REDIS_URL)
        conn.delete(f"{_CANCEL_FLAG_PREFIX}{job_id}")
    except Exception:  # noqa: BLE001
        pass


def get_rq_job_status(job_id: int, attempt_no: int | None = None) -> str | None:
    """查询 Redis 中指定任务在 RQ 的当前状态；若不存在或无法查询返回 None。"""
    effective_attempt = _resolve_job_attempt_no(job_id, attempt_no)
    keys = [rq_job_key(job_id, effective_attempt)]
    legacy_key = rq_job_key(job_id, None)
    if legacy_key not in keys:
        keys.append(legacy_key)
    try:
        from redis import Redis
        from rq.exceptions import NoSuchJobError
        from rq.job import Job as RQJob

        conn = Redis.from_url(settings.REDIS_URL)
        for key in keys:
            try:
                rq_job = RQJob.fetch(key, connection=conn)
                status = rq_job.get_status(refresh=True)
                if status is not None:
                    return str(status)
            except NoSuchJobError:
                continue
        return None
    except Exception as exc:  # noqa: BLE001
        logger.debug("查询 RQ 任务 #%s 状态失败: %s", job_id, exc)
        return None


def is_rq_job_active(job_id: int, attempt_no: int | None = None) -> bool:
    """判断任务是否已在 RQ 队列中处于排队/执行/延迟状态。"""
    status = get_rq_job_status(job_id, attempt_no=attempt_no)
    return status in ACTIVE_RQ_STATUSES


def rollback_unscheduled_job(
    job_id: int,
    reason: str,
    *,
    claim_token: str | None = None,
    allow_retry: bool = True,
) -> str:
    """当 RQ 入队跳过或失败时显式回滚 DB 状态，避免任务永久滞留在 running。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "running":
            return job.status if job is not None else "missing"
        if claim_token and job.claim_token != claim_token:
            return "stale_skipped"
        now = datetime.now(UTC)
        if allow_retry and job.is_idempotent and job.retry_count < job.max_retries:
            delay = max(1, resolve_retry_delay_seconds())
            job.retry_count += 1
            job.status = "retry_pending"
            job.next_retry_at = now + timedelta(seconds=delay)
            job.worker_id = ""
            job.claim_token = ""
            job.pid = None
            job.heartbeat_at = None
            job.lease_expires_at = None
            job.error_message = reason
            record_job_event(
                db,
                job_id=job.id,
                project_id=job.project_id,
                event_type="job.enqueue_rollback_retry",
                message=reason,
                progress=job.progress,
                data={"dispatch_mode": "rq", "next_retry_at": job.next_retry_at.isoformat()},
            )
            db.commit()
            return "retry_pending"

        job.status = "failed"
        job.finished_at = now
        job.claim_token = ""
        job.lease_expires_at = None
        job.next_retry_at = None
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
        return "failed"


def _acquire_enqueue_lock(conn: object, job_id: int, attempt_no: int) -> bool:
    """使用带 TTL 的 Redis 锁对同一 (job_id, attempt_no) 投递防重。"""
    try:
        return bool(conn.set(f"{_ENQUEUE_LOCK_PREFIX}{job_id}:{attempt_no}", "1", nx=True, ex=60))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return True


def _resolve_target_queue(job_type: str) -> str:
    if job_type == "web":
        return os.getenv("WEB_RQ_QUEUE_NAME", RQ_QUEUE_NAME).strip() or RQ_QUEUE_NAME
    return RQ_QUEUE_NAME


def enqueue_rq_job(
    entry_func: Callable[[int], str],
    job_id: int,
    *,
    timeout_seconds: int = 3600,
    attempt_no: int | None = None,
    delay_seconds: int = 0,
) -> bool:
    """将已抢占的任务按唯一 attempt ID 入队至 RQ；跳过返回 False，入队失败回滚 DB 并抛异常。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None or job.status != "running":
            logger.info("跳过 RQ 入队：任务 #%s 当前状态非 running", job_id)
            return False
        effective_timeout = max(60, int(job.timeout_seconds or timeout_seconds) + 60)
        effective_attempt = attempt_no if (attempt_no and attempt_no > 0) else max(1, int(job.attempt_no or 1))
        claim_token = job.claim_token
        target_queue = _resolve_target_queue(job.job_type)

    existing_status = get_rq_job_status(job_id, attempt_no=effective_attempt)
    if existing_status in ACTIVE_RQ_STATUSES:
        logger.warning(
            "任务 #%s (attempt=%s) 已存在于 RQ（status=%s），跳过重复入队",
            job_id,
            effective_attempt,
            existing_status,
        )
        return False

    try:
        from redis import Redis
        from rq import Queue

        conn = Redis.from_url(settings.REDIS_URL)
        if not _acquire_enqueue_lock(conn, job_id, effective_attempt):
            logger.warning("任务 #%s (attempt=%s) 未获取到 Redis 投递防重锁，跳过入队", job_id, effective_attempt)
            return False

        queue = Queue(target_queue, connection=conn)
        rq_key = rq_job_key(job_id, effective_attempt)
        if delay_seconds > 0:
            queue.enqueue_in(
                timedelta(seconds=delay_seconds),
                entry_func,
                job_id,
                job_id=rq_key,
                job_timeout=effective_timeout,
            )
        else:
            queue.enqueue(
                entry_func,
                job_id,
                job_id=rq_key,
                job_timeout=effective_timeout,
            )
        return True
    except Exception as exc:  # noqa: BLE001
        reason = f"RQ 队列投递失败（严禁降级本地线程池）：{exc}"
        logger.error("任务 #%s %s", job_id, reason)
        rollback_unscheduled_job(job_id, reason, claim_token=claim_token, allow_retry=False)
        raise AppError(503, "RQ_ENQUEUE_FAILED", reason) from exc


def try_stop_rq_job(job_id: int, attempt_no: int | None = None) -> None:
    """兜底向 RQ Worker 发送任务停止指令（仅应在协作式取消宽限期超时后调用）。"""
    effective_attempt = _resolve_job_attempt_no(job_id, attempt_no)
    keys = [rq_job_key(job_id, effective_attempt)]
    legacy_key = rq_job_key(job_id, None)
    if legacy_key not in keys:
        keys.append(legacy_key)
    try:
        from redis import Redis
        from rq.command import send_stop_job_command

        conn = Redis.from_url(settings.REDIS_URL)
        for key in keys:
            try:
                send_stop_job_command(conn, key)
            except Exception:  # noqa: BLE001
                continue
    except Exception as exc:  # noqa: BLE001
        logger.debug("发送 RQ 停止指令失败（job_id=%s）: %s", job_id, exc)
