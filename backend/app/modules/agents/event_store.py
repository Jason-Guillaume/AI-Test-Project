"""SuperAgent 持久化单调游标事件存储与真实 SSE 断线续传服务。

核心职责：
- 将里程碑事件经敏感脱敏后写入 PostgreSQL `superagent_events`（绝不逐 Token 写库）；
- 关联 `job_id` 时同步镜像写入统一执行层 `job_events`；
- 输出 schema_version="1.0" 的统一增量事件信封；
- 提供 `after_id` / `before_id` / `tail=True` 有界游标查询，以及支持 `Last-Event-ID`、`cursor.expired` 快照重置、15s 心跳与终态闭合的真实 SSE 生成器。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.agents.event_envelope import (
    EPHEMERAL_EVENT_TYPES,
    build_event_envelope,
    format_sse_event,
    redact_and_bound_payload,
)
from app.modules.agents.workspace_models import SuperAgentEvent, SuperAgentTask
from app.modules.execution.engine import execution_engine

EVENT_FAMILIES: frozenset[str] = frozenset(
    {
        "turn.accepted",
        "turn.cancelled",
        "context.resolving",
        "context.resolved",
        "rag.retrieval.started",
        "rag.retrieval.completed",
        "rag.retrieval.degraded",
        "skill.index.loaded",
        "skill.loaded",
        "skill.budget.trimmed",
        "model.attempt.started",
        "model.fallback.triggered",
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
        "tool.timeout",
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
        "cursor.expired",
        "stream.done",
        "stream.error",
    }
)

TERMINAL_TASK_PHASES: frozenset[str] = frozenset(
    {"completed", "failed", "partially_failed", "cancelled", "timed_out"}
)


def parse_event_cursor(raw: str | None) -> int:
    """解析 `Last-Event-ID` 请求头中的整数或 `evt_<id>` 单调游标。"""
    if not raw:
        return 0
    cleaned = raw.strip()
    if cleaned.startswith("evt_"):
        cleaned = cleaned[4:]
    return int(cleaned) if cleaned.isdigit() else 0


def serialize_event_envelope(ev: SuperAgentEvent) -> dict[str, Any]:
    """将 SuperAgentEvent 序列化为 schema_version='1.0' 的统一增量事件信封。"""
    raw_payload = dict(ev.payload_json or {})
    turn_id = raw_payload.get("turn_id")
    attempt_id = raw_payload.get("attempt_id")
    call_id = raw_payload.get("call_id")
    if attempt_id is None and ev.worker_run_id is not None and ev.attempt_no is not None:
        attempt_id = f"worker-{ev.worker_run_id}-att-{ev.attempt_no}"
    return build_event_envelope(
        event_type=ev.event_family,
        project_id=ev.project_id,
        sequence=ev.id,
        event_id=ev.id,
        cursor=ev.id,
        persisted=True,
        session_id=ev.session_id,
        turn_id=int(turn_id) if isinstance(turn_id, int) else None,
        task_id=ev.task_id,
        worker_id=ev.worker_run_id,
        attempt_id=str(attempt_id) if attempt_id else None,
        call_id=str(call_id) if isinstance(call_id, str) and call_id else None,
        correlation_id=ev.correlation_id or "",
        payload=raw_payload,
        timestamp=ev.created_at.isoformat() if ev.created_at else None,
        attempt_no=ev.attempt_no,
        plan_version=ev.plan_version,
        trace_id=ev.trace_id or "",
        job_id=ev.job_id,
        job_event_id=ev.job_event_id,
    )


def format_sse_frame(ev: SuperAgentEvent) -> str:
    """将持久化事件格式化为标准 SSE 帧（携带单调游标 `id:` 与点分 `event:` 名）。"""
    return format_sse_event(ev.event_family, serialize_event_envelope(ev), event_id=ev.id)


def _resolve_event_lineage(
    db: Session,
    *,
    task_id: int | None,
    worker_run_id: int | None,
    job_id: int | None,
    correlation_id: str,
    attempt_no: Any,
    plan_version: int | None,
) -> tuple[int | None, str, Any, int | None]:
    """补齐任务/Worker 级关联 job_id、correlation_id、plan_version 与 attempt_no。"""
    from app.modules.agents.workspace_models import SuperAgentWorkerRun

    eff_job, eff_corr, eff_attempt, eff_plan = job_id, correlation_id, attempt_no, plan_version
    if worker_run_id is not None and (eff_job is None or not eff_corr):
        worker = db.get(SuperAgentWorkerRun, worker_run_id)
        if worker is not None:
            eff_job = eff_job or worker.job_id
            eff_corr = eff_corr or worker.correlation_id
            eff_plan = eff_plan if eff_plan is not None else worker.plan_version
            eff_attempt = eff_attempt if eff_attempt is not None else worker.attempt_no
    if task_id is not None and (eff_job is None or not eff_corr):
        task = db.get(SuperAgentTask, task_id)
        if task is not None:
            eff_job = eff_job or task.parent_job_id
            eff_corr = eff_corr or task.correlation_id
            eff_plan = eff_plan if eff_plan is not None else task.current_plan_version
    return eff_job, eff_corr, eff_attempt, eff_plan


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
    turn_id: int | None = None,
    attempt_id: str | None = None,
    client_message_id: str | None = None,
    call_id: str | None = None,
) -> SuperAgentEvent:
    """脱敏落库单条里程碑 SuperAgentEvent，并事务性镜像至统一执行层 JobEvent。"""
    safe_payload = redact_and_bound_payload(payload, bound_tool_summaries=event_family.startswith("tool."))
    if turn_id is not None and "turn_id" not in safe_payload:
        safe_payload["turn_id"] = turn_id
    if client_message_id and "client_message_id" not in safe_payload:
        safe_payload["client_message_id"] = client_message_id
    if attempt_id and "attempt_id" not in safe_payload:
        safe_payload["attempt_id"] = attempt_id
    if call_id and "call_id" not in safe_payload:
        safe_payload["call_id"] = call_id

    eff_job, eff_corr, eff_attempt, eff_plan = _resolve_event_lineage(
        db,
        task_id=task_id,
        worker_run_id=worker_run_id,
        job_id=job_id,
        correlation_id=correlation_id,
        attempt_no=attempt_no if attempt_no is not None else safe_payload.get("attempt_no"),
        plan_version=plan_version,
    )
    ev = SuperAgentEvent(
        project_id=project_id,
        task_id=task_id,
        session_id=session_id,
        worker_run_id=worker_run_id,
        job_id=eff_job,
        event_family=event_family,
        payload_json=safe_payload,
        trace_id=trace_id or "",
        correlation_id=eff_corr or "",
        attempt_no=int(eff_attempt) if isinstance(eff_attempt, int) else None,
        plan_version=int(eff_plan) if isinstance(eff_plan, int) else None,
    )
    db.add(ev)
    db.flush()

    if eff_job is not None:
        summary_msg = str(
            safe_payload.get("message") or safe_payload.get("status_reason") or safe_payload.get("title") or event_family
        )[:500]
        raw_progress = safe_payload.get("progress")
        je = execution_engine.record_event(
            db,
            job_id=eff_job,
            project_id=project_id,
            event_type=event_family[:48],
            message=summary_msg,
            progress=int(raw_progress) if isinstance(raw_progress, int) else None,
            data={"superagent_event_id": ev.id, "correlation_id": ev.correlation_id, **safe_payload},
        )
        ev.job_event_id = je.id
    return ev


def emit_live_milestone_event(db: Session, **kwargs: Any) -> SuperAgentEvent | None:
    """优先使用独立短事务提交实时里程碑；遇同线程行锁冲突时自动降级到调用方事务，绝不自死锁。"""
    if kwargs.get("event_family") in EPHEMERAL_EVENT_TYPES:
        return None
    from app.modules.agents.models import AgentSession
    from app.modules.agents.workspace_models import SuperAgentWorkerRun

    task_id, session_id, worker_run_id = kwargs.get("task_id"), kwargs.get("session_id"), kwargs.get("worker_run_id")
    try:
        with Session(bind=db.get_bind(), autocommit=False, autoflush=False, expire_on_commit=False) as event_db:
            event_db.execute(text("SET LOCAL lock_timeout = '150ms'"))
            task_ok = task_id is None or event_db.get(SuperAgentTask, task_id) is not None
            session_ok = session_id is None or event_db.get(AgentSession, session_id) is not None
            worker_ok = worker_run_id is None or event_db.get(SuperAgentWorkerRun, worker_run_id) is not None
            if (task_id is not None or session_id is not None) and task_ok and session_ok and worker_ok:
                ev = emit_event(event_db, **kwargs)
                event_db.commit()
                return ev
    except DBAPIError:
        pass
    return emit_event(db, **kwargs)


def list_task_events(
    db: Session,
    project_id: int,
    task_id: int,
    after_id: int = 0,
    limit: int = 200,
    *,
    tail: bool = False,
    before_id: int | None = None,
) -> list[SuperAgentEvent]:
    """按项目与任务隔离查询有界事件页，支持增量 `after_id`、最新窗口 `tail=True` 与向前翻页 `before_id`。"""
    safe_limit = min(max(int(limit), 1), 500)
    stmt = select(SuperAgentEvent).where(SuperAgentEvent.project_id == project_id, SuperAgentEvent.task_id == task_id)
    if before_id is not None and int(before_id) > 0:
        rows = list(
            db.scalars(
                stmt.where(SuperAgentEvent.id < int(before_id)).order_by(SuperAgentEvent.id.desc()).limit(safe_limit)
            ).all()
        )
        rows.reverse()
        return rows
    if tail:
        if int(after_id) > 0:
            stmt = stmt.where(SuperAgentEvent.id > int(after_id))
        rows = list(db.scalars(stmt.order_by(SuperAgentEvent.id.desc()).limit(safe_limit)).all())
        rows.reverse()
        return rows
    return list(
        db.scalars(
            stmt.where(SuperAgentEvent.id > max(int(after_id), 0)).order_by(SuperAgentEvent.id.asc()).limit(safe_limit)
        ).all()
    )


def detect_expired_cursor(db: Session, project_id: int, task_id: int, after_id: int) -> dict[str, Any] | None:
    """检测续传游标是否落后于保留窗口或超出服务端最新事件 ID，触发快照重置契约。"""
    requested = int(after_id)
    if requested <= 0:
        return None
    earliest, latest = db.execute(
        select(func.min(SuperAgentEvent.id), func.max(SuperAgentEvent.id)).where(
            SuperAgentEvent.project_id == project_id, SuperAgentEvent.task_id == task_id
        )
    ).one()
    if earliest is None or latest is None:
        return {"requested_after_id": requested, "earliest_available_id": 0, "latest_event_id": 0, "action": "snapshot_reset"}
    if requested < int(earliest) or requested > int(latest):
        return {"requested_after_id": requested, "earliest_available_id": int(earliest), "latest_event_id": int(latest), "action": "snapshot_reset"}
    return None


def _poll_task_sse_batch(
    project_id: int, task_id: int, cursor: int, *, check_cursor: bool
) -> tuple[list[str], int, bool]:
    """在短生命周期会话中拉取一批任务 SSE 帧并检查过期游标与终态。"""
    frames: list[str] = []
    with SessionLocal() as db:
        task = db.scalar(
            select(SuperAgentTask).where(SuperAgentTask.id == task_id, SuperAgentTask.project_id == project_id)
        )
        if task is None:
            err = {"code": "TASK_NOT_FOUND", "message": "协作任务不存在", "recoverable": False}
            env = build_event_envelope(
                event_type="stream.error", project_id=project_id, task_id=task_id, sequence=cursor, payload=err, compat_fields=err
            )
            return [format_sse_event("error", env, event_id=cursor)], cursor, True

        if check_cursor:
            expired = detect_expired_cursor(db, project_id, task_id, cursor)
            if expired is not None:
                latest_id = int(expired["latest_event_id"])
                exp_env = build_event_envelope(
                    event_type="cursor.expired",
                    project_id=project_id,
                    task_id=task.id,
                    session_id=task.session_id,
                    sequence=latest_id,
                    correlation_id=task.correlation_id or "",
                    payload=expired,
                )
                frames.append(format_sse_event("cursor.expired", exp_env, event_id=latest_id))
                cursor = latest_id

        for ev in list_task_events(db, project_id, task_id, after_id=cursor, limit=200):
            cursor = ev.id
            frames.append(format_sse_frame(ev))

        if task.phase in TERMINAL_TASK_PHASES:
            for ev in list_task_events(db, project_id, task_id, after_id=cursor, limit=100):
                cursor = ev.id
                frames.append(format_sse_frame(ev))
            done_fields = {"task_id": task.id, "phase": task.phase, "status": task.status, "last_event_id": cursor}
            done_env = build_event_envelope(
                event_type="stream.done",
                project_id=project_id,
                task_id=task.id,
                session_id=task.session_id,
                sequence=cursor,
                correlation_id=task.correlation_id or "",
                payload=done_fields,
                compat_fields=done_fields,
            )
            frames.append(format_sse_event("done", done_env, event_id=cursor))
            return frames, cursor, True
    return frames, cursor, False


async def stream_task_events_sse(
    project_id: int,
    task_id: int,
    after_id: int = 0,
    *,
    poll_interval: float = 0.25,
    heartbeat_seconds: float = 15.0,
    max_seconds: float = 300.0,
) -> AsyncIterator[str]:
    """真实异步 SSE 事件流生成器：支持断线续传、`cursor.expired` 校验、15 秒心跳与终态闭合。"""
    cursor = max(int(after_id), 0)
    elapsed = 0.0
    since_last_frame = 0.0
    checked_cursor = False

    while elapsed < max_seconds:
        frames, cursor, finished = _poll_task_sse_batch(project_id, task_id, cursor, check_cursor=not checked_cursor)
        checked_cursor = True
        for frame in frames:
            since_last_frame = 0.0
            yield frame
        if finished:
            return
        if since_last_frame >= heartbeat_seconds:
            since_last_frame = 0.0
            yield ": heartbeat\n\n"
        await asyncio.sleep(poll_interval)
        elapsed += poll_interval
        since_last_frame += poll_interval
