"""平台运营看板只读聚合：按日执行量、状态分布、模型用量与可测量的运行健康。

- 全部来自数据库事实与实时探测，不调用外部模型；查询使用有界聚合（按日 GROUP BY，最多 90 天）；
- 跨模块数据通过表名做只读聚合，不导入上层模块；无法测量的健康项返回 unknown/unavailable，绝不显示为 0 或健康；
- 时间按 UTC 日切分，界面需展示时区。
"""
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, cast, column, func, select, table, text
from sqlalchemy.orm import Session
from sqlalchemy.types import Date

from app.modules.execution.models import Job
from app.modules.execution.rq_routes import consumer_queues, redis_client

_MODEL_CONFIGS = table("model_configs", column("organization_id"), column("model_kind"), column("provider"),
                       column("is_active"), column("total_tokens_used"), column("estimated_tokens_used"))
_TASKS = table("superagent_tasks", column("organization_id"), column("created_at"))
PIPELINE_JOB_TYPES = ("pipeline", "local_pipeline")
AGENT_JOB_TYPES = ("superagent_parent", "superagent_worker", "superagent_plan", "agent_task")
SCHEDULER_LOCK_KEY = os.getenv("SCHEDULER_LOCK_KEY", "atp:scheduler:leader_lock")


def _job_category(job_type: str) -> str:
    if job_type in PIPELINE_JOB_TYPES:
        return "pipeline"
    if job_type in AGENT_JOB_TYPES:
        return "agent"
    return "other"


def _daily(db: Session, since: datetime, days: int, org_id: int | None) -> list[dict[str, Any]]:
    day = cast(func.timezone("UTC", Job.created_at), Date)
    stmt = select(day.label("day"), Job.job_type, func.count()).where(Job.created_at >= since).group_by(day, Job.job_type)
    if org_id is not None:
        stmt = stmt.where(Job.organization_id == org_id)
    buckets: dict[str, dict[str, int]] = {}
    for d in range(days):
        key = (since + timedelta(days=d)).date().isoformat()
        buckets[key] = {"pipeline": 0, "agent": 0, "other": 0}
    for d, job_type, count in db.execute(stmt).all():
        buckets.setdefault(d.isoformat(), {"pipeline": 0, "agent": 0, "other": 0})[_job_category(job_type)] += count
    return [{"date": k, **v} for k, v in sorted(buckets.items())]


def _distribution(db: Session, since: datetime, org_id: int | None) -> dict[str, dict[str, int]]:
    stmt = select(Job.job_type, Job.status, func.count()).where(Job.created_at >= since).group_by(Job.job_type, Job.status)
    if org_id is not None:
        stmt = stmt.where(Job.organization_id == org_id)
    out: dict[str, dict[str, int]] = {"pipeline": {}, "agent": {}, "other": {}}
    for job_type, status, count in db.execute(stmt).all():
        bucket = out[_job_category(job_type)]
        bucket[status] = bucket.get(status, 0) + count
    return out


def _model_usage(db: Session, org_id: int | None) -> list[dict[str, Any]]:
    m = _MODEL_CONFIGS.c
    stmt = (select(m.model_kind, m.provider, func.count(), func.sum(cast(m.is_active, Integer)),
                   func.coalesce(func.sum(m.total_tokens_used), 0), func.coalesce(func.sum(m.estimated_tokens_used), 0))
            .group_by(m.model_kind, m.provider).order_by(m.model_kind, m.provider))
    if org_id is not None:
        stmt = stmt.where(m.organization_id == org_id)
    return [{"model_kind": kind, "provider": provider, "model_count": cnt, "active_count": int(active or 0),
             "total_tokens": int(tokens), "estimated_tokens": int(est)}
            for kind, provider, cnt, active, tokens, est in db.execute(stmt).all()]


def _redis_health() -> dict[str, Any]:
    from rq import Queue, Worker

    try:
        with redis_client() as conn:
            workers = Worker.all(connection=conn)
            ttl = conn.ttl(SCHEDULER_LOCK_KEY)
            lanes = {}
            for name in consumer_queues():
                queue = Queue(name, connection=conn)
                first = queue.get_jobs(length=1)
                enqueued = first[0].enqueued_at if first else None
                lanes[name] = {
                    "depth": queue.count,
                    "consumers": sum(name in worker.queue_names() for worker in workers),
                    "active": queue.started_job_registry.get_job_count(cleanup=False),
                    "oldest_seconds": max(0, int((datetime.now(UTC) - enqueued).total_seconds())) if enqueued else None,
                }
    except Exception as exc:  # noqa: BLE001
        return {"redis": {"status": "unavailable", "detail": type(exc).__name__}, "queue_depth": None,
                "workers": {"status": "unknown"}, "scheduler": {"status": "unknown"}}
    return {
        "redis": {"status": "ok"},
        "queue_depth": sum(lane["depth"] for lane in lanes.values()),
        "queues": lanes,
        "workers": {"status": "ok" if workers else "unavailable", "count": len(workers),
                    "last_heartbeat": max((w.last_heartbeat.isoformat() for w in workers if w.last_heartbeat), default=None)},
        "scheduler": {"status": "ok" if ttl and ttl > 0 else "unavailable", "leader_lock_ttl_seconds": ttl if ttl and ttl > 0 else None},
    }


def _db_health(db: Session) -> dict[str, Any]:
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok"}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "detail": type(exc).__name__}


class PlatformDashboardService:
    @staticmethod
    def build(db: Session, *, days: int = 14, organization_id: int | None = None, include_health: bool = True) -> dict[str, Any]:
        days = max(1, min(days, 90))
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        since = today - timedelta(days=days - 1)
        dist = _distribution(db, since, organization_id)
        tasks_stmt = select(func.count()).select_from(_TASKS).where(_TASKS.c.created_at >= since)
        if organization_id is not None:
            tasks_stmt = tasks_stmt.where(_TASKS.c.organization_id == organization_id)
        health: dict[str, Any] = {"database": _db_health(db)}
        if include_health:
            health.update(_redis_health())
        return {
            "range": {"since": since.isoformat(), "until": datetime.now(UTC).isoformat(), "days": days, "timezone": "UTC"},
            "organization_id": organization_id,
            "kpis": {
                "pipeline_runs": sum(dist["pipeline"].values()),
                "agent_jobs": sum(dist["agent"].values()),
                "agent_tasks": db.scalar(tasks_stmt) or 0,
                "other_jobs": sum(dist["other"].values()),
            },
            "daily": _daily(db, since, days, organization_id),
            "status_distribution": dist,
            "model_usage": _model_usage(db, organization_id),
            "model_usage_scope": "模型配置累计用量（非时间窗口）",
            "health": health,
            "refreshed_at": datetime.now(UTC).isoformat(),
        }
