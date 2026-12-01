"""流水线按需定时调度器（集成 APScheduler + croniter）。

仅在用户或 Agent 显式启用流水线定时触发时按需注册，不常驻空转外部 CI 轮询。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from croniter import croniter

from app.core.errors import AppError

logger = logging.getLogger(__name__)


def validate_cron_expression(expr: str) -> datetime:
    """校验 5 段标准 Cron 表达式并返回下一次触发时间（UTC）。"""
    cleaned = expr.strip()
    if not cleaned:
        raise AppError(400, "INVALID_CRON", "Cron 表达式不能为空")
    parts = cleaned.split()
    if len(parts) != 5 or not croniter.is_valid(cleaned):
        raise AppError(400, "INVALID_CRON", f"无效的 5 段 Cron 表达式：{expr}")
    now = datetime.now(UTC)
    return croniter(cleaned, now).get_next(datetime)


class PipelineScheduler:
    """基于 APScheduler BackgroundScheduler 的按需流水线定时调度器。"""

    def __init__(self) -> None:
        self._scheduler = BackgroundScheduler(timezone=UTC)
        self._started = False

    def ensure_started(self) -> None:
        if not self._started:
            self._scheduler.start()
            self._started = True

    def sync_pipeline_schedule(
        self,
        *,
        pipeline_id: int,
        cron_expr: str,
        enabled: bool,
        callback: Callable[[int], None],
    ) -> datetime | None:
        """根据流水线配置按需添加、更新或移除定时触发任务。"""
        job_id = f"pipeline_schedule_{pipeline_id}"
        if not enabled or not cron_expr.strip():
            if self._started and self._scheduler.get_job(job_id):
                self._scheduler.remove_job(job_id)
            return None

        next_fire = validate_cron_expression(cron_expr)
        self.ensure_started()
        trigger = CronTrigger.from_crontab(cron_expr.strip(), timezone=UTC)
        self._scheduler.add_job(
            callback,
            trigger=trigger,
            args=[pipeline_id],
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        return next_fire

    def remove_pipeline_schedule(self, pipeline_id: int) -> None:
        job_id = f"pipeline_schedule_{pipeline_id}"
        if self._started and self._scheduler.get_job(job_id):
            self._scheduler.remove_job(job_id)

    def shutdown(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False


pipeline_scheduler = PipelineScheduler()
