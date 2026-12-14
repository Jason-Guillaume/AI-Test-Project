"""独立 APScheduler 定时调度入口（通过 Redis 分布式锁保证单实例调度不重复触发）。

启动方式：
    python -m app.workers.scheduler_entry
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
import uuid
from typing import Any

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging
from app.modules.agents.workspace_dispatch import dispatch_workspace_jobs
from app.modules.execution.engine import execution_engine
from app.workers.rq_worker import register_all_handlers

logger = logging.getLogger(__name__)

SCHEDULER_LOCK_KEY = os.getenv("SCHEDULER_LOCK_KEY", "atp:scheduler:leader_lock")
SCHEDULER_LOCK_TTL_SECONDS = int(os.getenv("SCHEDULER_LOCK_TTL_SECONDS", "30"))
SCHEDULER_SYNC_INTERVAL_SECONDS = int(os.getenv("SCHEDULER_SYNC_INTERVAL_SECONDS", "30"))
STALE_RECOVERY_INTERVAL_SECONDS = int(os.getenv("STALE_RECOVERY_INTERVAL_SECONDS", "60"))
AUTO_SUMMARY_RECONCILE_INTERVAL_SECONDS = int(os.getenv("AUTO_SUMMARY_RECONCILE_INTERVAL_SECONDS", "60"))

_RENEW_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("expire", KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_RELEASE_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
end
return 0
"""


class RedisDistributedLock:
    """基于 Redis SET NX EX + Lua 原子校验的分布式主节点锁。"""

    def __init__(self, redis_url: str, key: str = SCHEDULER_LOCK_KEY, ttl_seconds: int = SCHEDULER_LOCK_TTL_SECONDS) -> None:
        from redis import Redis

        self._conn = Redis.from_url(redis_url)
        self._key = key
        self._ttl = max(10, ttl_seconds)
        self._token = f"{os.getpid()}-{uuid.uuid4().hex}"

    def acquire(self) -> bool:
        return bool(self._conn.set(self._key, self._token, nx=True, ex=self._ttl))

    def renew(self) -> bool:
        return bool(self._conn.eval(_RENEW_LUA, 1, self._key, self._token, str(self._ttl)))

    def release(self) -> bool:
        try:
            return bool(self._conn.eval(_RELEASE_LUA, 1, self._key, self._token))
        except Exception as exc:  # noqa: BLE001
            logger.warning("释放调度器分布式锁异常: %s", exc)
            return False


def _scheduled_pipeline_callback(pipeline_id: int) -> None:
    """独立调度主节点触发回调：调用原子派发服务（去重 + 防重叠 + 服务身份鉴权）。"""
    from app.modules.automation.schedule_dispatcher import dispatch_scheduled_occurrence

    with SessionLocal() as sdb:
        dispatch_scheduled_occurrence(sdb, pipeline_id)


def sync_published_pipeline_schedules() -> int:
    """从数据库加载已发布且启用定时调度的流水线，幂等同步至独立 APScheduler 并清理失效任务。"""
    from app.modules.automation.models import Pipeline
    from app.modules.automation.scheduler import pipeline_scheduler

    active_ids: set[int] = set()
    with SessionLocal() as db:
        pipelines = db.scalars(
            select(Pipeline).where(
                Pipeline.status == "published",
                Pipeline.schedule_enabled.is_(True),
            )
        ).all()
        for pipe in pipelines:
            if pipe.schedule_cron and pipe.schedule_cron.strip():
                try:
                    pipeline_scheduler.sync_pipeline_schedule(
                        pipeline_id=pipe.id,
                        cron_expr=pipe.schedule_cron,
                        enabled=True,
                        callback=_scheduled_pipeline_callback,
                        timezone_name=pipe.schedule_timezone or "UTC",
                        schedule_revision=pipe.schedule_revision or 1,
                        misfire_grace_seconds=pipe.schedule_misfire_grace_seconds or 300,
                    )
                    active_ids.add(pipe.id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("同步流水线 #%s 定时配置失败：%s", pipe.id, exc)
    pipeline_scheduler.prune_stale_pipeline_jobs(active_ids)
    return len(active_ids)


def _register_maintenance_jobs(scheduler: Any) -> None:
    """注册周期性流水线定时同步与租约过期任务恢复巡检。"""
    scheduler.ensure_started()
    scheduler._scheduler.add_job(
        dispatch_workspace_jobs, trigger="interval", seconds=2, id="atp_dispatch_workspace_jobs",
        replace_existing=True, max_instances=1, coalesce=True, next_run_time=None,
    )
    scheduler._scheduler.resume_job("atp_dispatch_workspace_jobs")
    scheduler._scheduler.add_job(
        lambda: execution_engine.dispatch_pending_jobs(),
        trigger="interval",
        seconds=2,
        id="atp_dispatch_pending_jobs",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler._scheduler.add_job(
        sync_published_pipeline_schedules,
        trigger="interval",
        seconds=SCHEDULER_SYNC_INTERVAL_SECONDS,
        id="atp_sync_pipeline_schedules",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler._scheduler.add_job(
        lambda: execution_engine.recover_stale_jobs(),
        trigger="interval",
        seconds=STALE_RECOVERY_INTERVAL_SECONDS,
        id="atp_recover_stale_jobs",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    from app.modules.knowledge.summaries.auto_scheduler import reconcile_all_pending_auto_summaries

    scheduler._scheduler.add_job(
        reconcile_all_pending_auto_summaries,
        trigger="interval",
        seconds=AUTO_SUMMARY_RECONCILE_INTERVAL_SECONDS,
        id="atp_reconcile_pending_auto_summaries",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )


def run_scheduler_service(stop_event: threading.Event | None = None) -> None:
    """启动单实例受控调度服务：持有 Redis 分布式锁期间运行 APScheduler，失锁立即停止。"""
    configure_logging()
    register_all_handlers()

    from app.modules.automation.scheduler import pipeline_scheduler

    stop_flag = stop_event or threading.Event()
    lock = RedisDistributedLock(settings.REDIS_URL)
    renew_interval = max(3, SCHEDULER_LOCK_TTL_SECONDS // 3)

    logger.info("调度器入口启动，尝试竞争 Redis 分布式主锁（key=%s）", SCHEDULER_LOCK_KEY)
    while not stop_flag.is_set():
        if not lock.acquire():
            time.sleep(min(5, renew_interval))
            continue

        logger.info("已获取 Redis 分布式调度锁，开始运行 APScheduler 单实例调度")
        try:
            synced = sync_published_pipeline_schedules()
            _register_maintenance_jobs(pipeline_scheduler)
            logger.info("已同步 %s 条已发布定时流水线", synced)

            while not stop_flag.is_set():
                time.sleep(renew_interval)
                if not lock.renew():
                    logger.warning("Redis 分布式调度锁续期失败，立即暂停本实例 APScheduler")
                    break
        finally:
            pipeline_scheduler.shutdown()
            lock.release()


def main() -> int:
    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        logger.info("收到退出信号，准备优雅关闭调度器")
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    run_scheduler_service(stop_event=stop_event)
    return 0


if __name__ == "__main__":
    sys.exit(main())
