"""流水线时区感知定时调度器（集成 APScheduler + croniter + ZoneInfo）。

设计契约（CI-2）：
1. 仅由独立选举后的调度器主进程（scheduler_entry.py）持有并注册触发器，API 进程严禁本地重复注册；
2. 完整支持 IANA 时区（新调度默认 Asia/Shanghai，历史 UTC 调度保持 UTC 不静默重解释）；
3. 内部维护触发器指纹，配置未变更时绝不反复 replace_existing 重置下一次触发时间；
4. 配置有界 misfire_grace_time 与 coalesce=True，防止崩溃重启期间重复回放或静默丢失。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from croniter import croniter

from app.core.errors import AppError

logger = logging.getLogger(__name__)


def resolve_timezone(tz_name: str | None) -> ZoneInfo:
    """校验并返回 IANA 时区对象，默认保留 UTC 以兼容既有记录。"""
    cleaned = (tz_name or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as exc:
        raise AppError(400, "INVALID_TIMEZONE", f"无效的 IANA 时区：{cleaned}") from exc


def validate_cron_expression(expr: str, timezone_name: str = "UTC") -> datetime:
    """校验 5 段标准 Cron 表达式与 IANA 时区，返回下一次触发时间（UTC）。"""
    cleaned = expr.strip()
    if not cleaned:
        raise AppError(400, "INVALID_CRON", "Cron 表达式不能为空")
    parts = cleaned.split()
    if len(parts) != 5 or not croniter.is_valid(cleaned):
        raise AppError(400, "INVALID_CRON", f"无效的 5 段 Cron 表达式：{expr}")
    tz = resolve_timezone(timezone_name)
    now_local = datetime.now(tz)
    next_local = croniter(cleaned, now_local).get_next(datetime)
    return next_local.astimezone(UTC)


def preview_cron_occurrences(
    expr: str,
    timezone_name: str = "Asia/Shanghai",
    *,
    count: int = 5,
    base_time_utc: datetime | None = None,
) -> list[dict[str, str]]:
    """预览未来 N 次计划触发时刻（同时返回本地时区 ISO 与 UTC ISO）。"""
    tz = resolve_timezone(timezone_name)
    cleaned = expr.strip()
    parts = cleaned.split()
    if len(parts) != 5 or not croniter.is_valid(cleaned):
        raise AppError(400, "INVALID_CRON", f"无效的 5 段 Cron 表达式：{expr}")
    anchor_utc = (base_time_utc or datetime.now(UTC)).astimezone(UTC)
    itr = croniter(cleaned, anchor_utc.astimezone(tz))
    safe_count = max(1, min(count, 20))
    items: list[dict[str, str]] = []
    for _ in range(safe_count):
        local_dt = itr.get_next(datetime)
        if local_dt.tzinfo is None:
            local_dt = local_dt.replace(tzinfo=tz)
        utc_dt = local_dt.astimezone(UTC)
        items.append({"local": local_dt.isoformat(), "utc": utc_dt.isoformat()})
    return items


class PipelineScheduler:
    """仅由独立调度主节点运行的 APScheduler 封装，按指纹幂等同步。"""

    def __init__(self) -> None:
        self._scheduler = BackgroundScheduler(timezone=UTC)
        self._started = False
        self._fingerprints: dict[str, tuple[str, str, int, int]] = {}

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
        timezone_name: str = "UTC",
        schedule_revision: int = 1,
        misfire_grace_seconds: int = 300,
    ) -> datetime | None:
        """幂等同步单条流水线调度任务：配置未变时保留原触发器，禁用时移除。"""
        job_id = f"pipeline_schedule_{pipeline_id}"
        cleaned_cron = cron_expr.strip()
        if not enabled or not cleaned_cron:
            self.remove_pipeline_schedule(pipeline_id)
            return None

        tz = resolve_timezone(timezone_name)
        next_fire = validate_cron_expression(cleaned_cron, timezone_name)
        grace = max(10, min(int(misfire_grace_seconds or 300), 3600))
        fp = (cleaned_cron, tz.key, int(schedule_revision), grace)

        self.ensure_started()
        existing = self._scheduler.get_job(job_id)
        if existing is not None and self._fingerprints.get(job_id) == fp:
            return existing.next_run_time.astimezone(UTC) if existing.next_run_time else next_fire

        trigger = CronTrigger.from_crontab(cleaned_cron, timezone=tz)
        self._scheduler.add_job(
            callback,
            trigger=trigger,
            args=[pipeline_id],
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=grace,
        )
        self._fingerprints[job_id] = fp
        return next_fire

    def prune_stale_pipeline_jobs(self, active_pipeline_ids: set[int]) -> int:
        """移除已禁用、已归档或已删除的流水线定时任务。"""
        if not self._started:
            return 0
        removed = 0
        for job in list(self._scheduler.get_jobs()):
            if not job.id.startswith("pipeline_schedule_"):
                continue
            try:
                pid = int(job.id.removeprefix("pipeline_schedule_"))
            except ValueError:
                continue
            if pid not in active_pipeline_ids:
                self._scheduler.remove_job(job.id)
                self._fingerprints.pop(job.id, None)
                removed += 1
        return removed

    def remove_pipeline_schedule(self, pipeline_id: int) -> None:
        job_id = f"pipeline_schedule_{pipeline_id}"
        self._fingerprints.pop(job_id, None)
        if self._started and self._scheduler.get_job(job_id):
            self._scheduler.remove_job(job_id)

    def shutdown(self) -> None:
        self._fingerprints.clear()
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False
            self._scheduler = BackgroundScheduler(timezone=UTC)


pipeline_scheduler = PipelineScheduler()
