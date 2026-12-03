"""SuperAgent 持久化单调游标事件存储与真实 SSE 断线续传服务。

核心职责：
- 统一将八大事件家族经敏感脱敏后写入 PostgreSQL `superagent_events`；
- 关联 `job_id` 时同步镜像写入统一执行层 `job_events`；
- 提供基于单调自增游标 `id` 的分页查询与真实异步 SSE 生成器（支持 `Last-Event-ID`、15s 心跳与终态闭合）。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.redaction import redact_sensitive_data
from app.modules.agents.workspace_models import SuperAgentEvent, SuperAgentTask
from app.modules.execution.engine import execution_engine

# 强制保留的八大事件家族及暂停/恢复确认事件
EVENT_FAMILIES: frozenset[str] = frozenset(
    {
        "session.message.delta",
        "session.message.completed",
        "task.created",
        "task.plan.generated",
        "task.plan.updated",
        "task.started",
        "task.completed",
        "task.failed",
        "task.cancelled",
        "task.pause_requested",
        "task.paused",
        "task.resumed",
        "worker.queued",
        "worker.started",
        "worker.progress",
        "worker.completed",
        "worker.failed",
        "worker.retrying",
        "worker.cancelled",
        "worker.paused",
        "tool.started",
        "tool.completed",
        "tool.failed",
        "human.input.required",
        "human.input.submitted",
        "approval.required",
        "approval.approved",
        "approval.rejected",
        "artifact.created",
        "artifact.updated",
        "artifact.reviewed",
        "artifact.committed",
        "usage.updated",
    }
)

TERMINAL_TASK_PHASES: frozenset[str] = frozenset(
    {"completed", "failed", "partially_failed", "cancelled", "timed_out"}
)


def serialize_event_envelope(ev: SuperAgentEvent) -> dict[str, Any]:
    """将 SuperAgentEvent 序列化为标准事件信封（契约字段与 SSE data 一致）。"""
    return {
        "event_id": ev.id,
        "id": ev.id,
        "event_type": ev.event_family,
        "event_family": ev.event_family,
        "project_id": ev.project_id,
        "task_id": ev.task_id,
        "session_id": ev.session_id,
        "worker_run_id": ev.worker_run_id,
        "job_id": ev.job_id,
        "job_event_id": ev.job_event_id,
        "correlation_id": ev.correlation_id or "",
        "attempt_no": ev.attempt_no,
        "plan_version": ev.plan_version,
        "trace_id": ev.trace_id,
        "timestamp": ev.created_at.isoformat() if ev.created_at else None,
        "payload": ev.payload_json or {},
    }


def format_sse_frame(ev: SuperAgentEvent) -> str:
    """将持久化事件格式化为标准 SSE 帧（携带单调游标 id 与规范 event 名）。"""
    data = json.dumps(serialize_event_envelope(ev), ensure_ascii=False)
    return f"id: {ev.id}\nevent: {ev.event_family}\ndata: {data}\n\n"


def emit_event(
    db: Session,
    *,
    project_id: int,
    event_family: str,
    payload: dict[str, Any] | None,
    task_id: int | None = None,
    session_id: int | None = None,
    worker_run_id: int | None = None,
    job_id: int | None = None,
    trace_id: str = "",
    correlation_id: str = "",
    attempt_no: int | None = None,
    plan_version: int | None = None,
) -> SuperAgentEvent:
    """脱敏落库单条 SuperAgentEvent，并事务性镜像至统一执行层 JobEvent 作为有序投影。"""
    from app.modules.agents.workspace_models import SuperAgentWorkerRun

    safe_payload = redact_sensitive_data(payload or {})
    if not isinstance(safe_payload, dict):
        safe_payload = {"value": safe_payload}

    effective_job_id = job_id
    effective_corr = correlation_id
    effective_plan_ver = plan_version
    effective_attempt = attempt_no if attempt_no is not None else safe_payload.get("attempt_no")

    if worker_run_id is not None and (effective_job_id is None or not effective_corr):
        w = db.get(SuperAgentWorkerRun, worker_run_id)
        if w is not None:
            effective_job_id = effective_job_id or w.job_id
            effective_corr = effective_corr or w.correlation_id
            effective_plan_ver = effective_plan_ver if effective_plan_ver is not None else w.plan_version
            effective_attempt = effective_attempt if effective_attempt is not None else w.attempt_no
    if task_id is not None and (effective_job_id is None or not effective_corr):
        t = db.get(SuperAgentTask, task_id)
        if t is not None:
            effective_job_id = effective_job_id or t.parent_job_id
            effective_corr = effective_corr or t.correlation_id
            effective_plan_ver = effective_plan_ver if effective_plan_ver is not None else t.current_plan_version

    ev = SuperAgentEvent(
        project_id=project_id,
        task_id=task_id,
        session_id=session_id,
        worker_run_id=worker_run_id,
        job_id=effective_job_id,
        event_family=event_family,
        payload_json=safe_payload,
        trace_id=trace_id or "",
        correlation_id=effective_corr or "",
        attempt_no=int(effective_attempt) if isinstance(effective_attempt, int) else None,
        plan_version=int(effective_plan_ver) if isinstance(effective_plan_ver, int) else None,
    )
    db.add(ev)
    db.flush()

    if effective_job_id is not None:
        summary_msg = str(
            safe_payload.get("message")
            or safe_payload.get("status_reason")
            or safe_payload.get("title")
            or event_family
        )[:500]
        raw_progress = safe_payload.get("progress")
        progress = int(raw_progress) if isinstance(raw_progress, int) else None
        je = execution_engine.record_event(
            db,
            job_id=effective_job_id,
            project_id=project_id,
            event_type=event_family[:48],
            message=summary_msg,
            progress=progress,
            data={"superagent_event_id": ev.id, "correlation_id": ev.correlation_id, **safe_payload},
        )
        ev.job_event_id = je.id
    return ev


def list_task_events(
    db: Session,
    project_id: int,
    task_id: int,
    after_id: int = 0,
    limit: int = 200,
) -> list[SuperAgentEvent]:
    """按项目与任务隔离，增量拉取游标 after_id 之后的持久化事件列表。"""
    safe_limit = min(max(int(limit), 1), 500)
    stmt = (
        select(SuperAgentEvent)
        .where(
            SuperAgentEvent.project_id == project_id,
            SuperAgentEvent.task_id == task_id,
            SuperAgentEvent.id > max(int(after_id), 0),
        )
        .order_by(SuperAgentEvent.id.asc())
        .limit(safe_limit)
    )
    return list(db.scalars(stmt).all())


async def stream_task_events_sse(
    project_id: int,
    task_id: int,
    after_id: int = 0,
    *,
    poll_interval: float = 0.25,
    heartbeat_seconds: float = 15.0,
    max_seconds: float = 300.0,
) -> AsyncIterator[str]:
    """真实异步 SSE 事件流生成器：支持断线续传、15 秒心跳与终态安全闭合。"""
    cursor = max(int(after_id), 0)
    elapsed = 0.0
    since_last_frame = 0.0

    while elapsed < max_seconds:
        with SessionLocal() as db:
            task = db.scalar(
                select(SuperAgentTask).where(
                    SuperAgentTask.id == task_id,
                    SuperAgentTask.project_id == project_id,
                )
            )
            if task is None:
                err = json.dumps({"code": "TASK_NOT_FOUND", "message": "协作任务不存在"}, ensure_ascii=False)
                yield f"event: error\ndata: {err}\n\n"
                return

            events = list_task_events(db, project_id, task_id, after_id=cursor, limit=200)
            for ev in events:
                cursor = ev.id
                since_last_frame = 0.0
                yield format_sse_frame(ev)

            if task.phase in TERMINAL_TASK_PHASES:
                # 终态前再补拉一次确保无遗漏事件
                tail = list_task_events(db, project_id, task_id, after_id=cursor, limit=100)
                for ev in tail:
                    cursor = ev.id
                    yield format_sse_frame(ev)
                done_payload = json.dumps(
                    {"task_id": task.id, "phase": task.phase, "status": task.status, "last_event_id": cursor},
                    ensure_ascii=False,
                )
                yield f"event: done\ndata: {done_payload}\n\n"
                return

        if since_last_frame >= heartbeat_seconds:
            since_last_frame = 0.0
            yield ": heartbeat\n\n"

        await asyncio.sleep(poll_interval)
        elapsed += poll_interval
        since_last_frame += poll_interval
