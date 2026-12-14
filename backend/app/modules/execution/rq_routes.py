"""执行队列路由、状态核对与有界 Redis 访问。"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from rq.exceptions import NoSuchJobError
from rq.job import Job as RedisJob

from app.core.config import settings

logger = logging.getLogger(__name__)
LEGACY_QUEUE = "atp_execution"
AGENT_QUEUE = "atp_agent"
PIPELINE_QUEUE = "atp_pipeline"
BACKGROUND_QUEUE = "atp_background"
_ROUTES = {
    "agent_task": AGENT_QUEUE,
    "knowledge_business_sync": BACKGROUND_QUEUE,
    "superagent_worker": AGENT_QUEUE,
    "superagent_plan": AGENT_QUEUE,
    "superagent_review": AGENT_QUEUE,
    "knowledge_index": BACKGROUND_QUEUE,
    "knowledge_rebuild": BACKGROUND_QUEUE,
    "knowledge_summary": BACKGROUND_QUEUE,
    "knowledge_projection": BACKGROUND_QUEUE,
}


def resolve_queue(job_type: str) -> str:
    if job_type == "web":
        return os.getenv("WEB_RQ_QUEUE_NAME", "").strip() or PIPELINE_QUEUE
    return _ROUTES.get(job_type, PIPELINE_QUEUE)


def consumer_queues() -> tuple[str, ...]:
    return tuple(dict.fromkeys((AGENT_QUEUE, PIPELINE_QUEUE, BACKGROUND_QUEUE, LEGACY_QUEUE, resolve_queue("web"))))


def redis_client() -> Redis:
    return Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2, retry=Retry(NoBackoff(), 0))


class QueueState(StrEnum):
    ACTIVE = "active"
    TERMINAL = "terminal"
    NOT_FOUND = "not_found"
    UNKNOWN = "unknown"


def _as_utc(value: datetime) -> datetime:
    """将 RQ 返回的 naive/aware 时间统一归一化为 UTC aware 时间。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def probe_claim(conn: Redis, key: str) -> QueueState:
    """以全局 RQ 作业标识核对所有队列，传输错误不视为任务消失。"""
    try:
        job = RedisJob.fetch(key, connection=conn)
        raw = job.get_status(refresh=False)
        status = getattr(raw, "value", raw)
        if status in {"finished", "failed", "stopped", "canceled"}:
            return QueueState.TERMINAL
        if status in {"queued", "scheduled", "deferred", "rate_limited", "ready_to_enqueue"}:
            return QueueState.ACTIVE
        if status == "started":
            # 仅在硬超时和宽限期都已过去且执行登记与进程心跳均已消失时回收。
            heartbeat = job.last_heartbeat or job.started_at
            if heartbeat and job.timeout and job.timeout > 0:
                deadline = _as_utc(heartbeat) + timedelta(seconds=job.timeout + 120)
                worker_alive = bool(job.worker_name) and bool(conn.exists(f"rq:worker:{job.worker_name}"))
                if datetime.now(UTC) > deadline and not job.get_executions() and not worker_alive:
                    logger.warning("检测到超时且无执行登记的 RQ 作业")
                    return QueueState.NOT_FOUND
            return QueueState.ACTIVE
    except NoSuchJobError:
        return QueueState.NOT_FOUND
    except Exception as exc:  # noqa: BLE001
        logger.warning("无法核对 RQ 租约，保留所有权：%s", type(exc).__name__)
    return QueueState.UNKNOWN
