"""SuperAgent 持久会话轮次游标断线重连 SSE 生成器（E0 / E3）。

职责边界：
- 支持 `after_id` / `Last-Event-ID` 断线重连：返回当前权威状态快照再续接持久化增量事件；
- 游标超出保留窗口时发射 `cursor.expired` 与重置快照（`reset=True`）；
- 运行中轮次支持本进程多观察者实时续接及跨进程 DB 轮询续接，断连仅退订观察者，绝不取消后台轮次。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from app.core.database import SessionLocal
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_event_history import (
    detect_turn_cursor_expired,
    query_turn_persisted_events,
    summarize_turn_event_history,
)
from app.modules.agents.conversation_reconcile import reconcile_expired_turn_record
from app.modules.agents.conversation_signal_bus import ObserverChannel
from app.modules.agents.conversation_stream_hub import TurnExecution, conversation_turn_hub
from app.modules.agents.conversation_turns import (
    ACTIVE_TURN_STATUSES,
    TERMINAL_TURN_STATUSES,
    turn_operation_name,
)
from app.modules.agents.event_envelope import TurnSseEmitter, build_event_envelope, format_sse_event
from app.modules.agents.event_store import format_sse_frame


def _build_terminal_reconnect_frame(rec: SuperAgentIdempotencyRecord, *, session_id: int, cursor: int) -> str:
    snap = dict(rec.response_json or {})
    corr = f"corr_{session_id}_{rec.id}"
    task_id = snap.get("task_id") if isinstance(snap.get("task_id"), int) else None
    if rec.status == "completed":
        result = dict(snap.get("result") or {})
        result.setdefault("session_id", session_id)
        result.setdefault("client_message_id", rec.idempotency_key)
        result.setdefault("user_message_id", snap.get("user_message_id") or rec.resource_id)
        result.setdefault("reply", snap.get("reply") or "")
        result.setdefault("task_id", task_id)
        result["turn_phase"] = "completed"
        done_payload = {
            "turn_id": rec.id, "client_message_id": rec.idempotency_key,
            "task_id": task_id, "phase": "completed", "last_event_id": cursor,
        }
        env = build_event_envelope(
            event_type="stream.done", project_id=rec.project_id, session_id=session_id, turn_id=rec.id,
            task_id=task_id, sequence=cursor, persisted=False, cursor=None, correlation_id=corr,
            payload=done_payload, compat_fields=result,
        )
        return format_sse_event("done", env, event_id=cursor)
    err = {
        "code": snap.get("error_code") or ("SESSION_CANCELLED" if rec.status == "cancelled" else "CONVERSATION_STREAM_FAILED"),
        "message": snap.get("error_message") or ("用户已停止当前回复" if rec.status == "cancelled" else "轮次执行失败"),
        "recoverable": rec.status == "failed",
        "phase": rec.status,
    }
    env = build_event_envelope(
        event_type="stream.error", project_id=rec.project_id, session_id=session_id, turn_id=rec.id,
        task_id=task_id, sequence=cursor, persisted=False, cursor=None, correlation_id=corr,
        payload=err, compat_fields=err,
    )
    return format_sse_event("error", env, event_id=cursor)


def _load_turn_reconnect_bootstrap(
    project_id: int, session_id: int, turn_id: int, cursor: int, live_exec: TurnExecution | None
) -> tuple[list[str], int, set[int], str]:
    """加载轮次权威快照、检测过期游标并重放持久增量帧。"""
    frames: list[str] = []
    seen_ids: set[int] = set()
    now = datetime.now(UTC)
    with SessionLocal() as db:
        rec = db.get(SuperAgentIdempotencyRecord, turn_id)
        if rec is None or rec.project_id != project_id or rec.operation != turn_operation_name(session_id):
            err = {"code": "CONVERSATION_TURN_NOT_FOUND", "message": "未找到对应的消息轮次记录", "recoverable": False}
            env = build_event_envelope(
                event_type="stream.error", project_id=project_id, session_id=session_id,
                turn_id=turn_id, sequence=cursor, payload=err, compat_fields=err,
            )
            return [format_sse_event("error", env, event_id=cursor)], cursor, seen_ids, "failed"
        if rec.status in ACTIVE_TURN_STATUSES and live_exec is None and (rec.lease_expires_at is None or rec.lease_expires_at <= now):
            reconcile_expired_turn_record(db, rec, session_id=session_id, allow_single_takeover=False)
            db.refresh(rec)

        snap = dict(rec.response_json or {})
        live_snap = live_exec.snapshot() if live_exec is not None else None
        task_id = snap.get("task_id") if isinstance(snap.get("task_id"), int) else None
        latest_id, history_available = summarize_turn_event_history(db, project_id=project_id, session_id=session_id, turn_id=turn_id)
        expired = detect_turn_cursor_expired(db, project_id=project_id, session_id=session_id, turn_id=turn_id, after_id=cursor)
        corr = f"corr_{session_id}_{turn_id}"
        if expired is not None:
            exp_id = int(expired["latest_event_id"])
            exp_env = build_event_envelope(
                event_type="cursor.expired", project_id=project_id, session_id=session_id, turn_id=turn_id,
                task_id=task_id, sequence=exp_id, persisted=False, cursor=None, correlation_id=corr, payload=expired,
            )
            frames.append(format_sse_event("cursor.expired", exp_env, event_id=exp_id))
            cursor = exp_id

        reply_val = snap.get("reply") if rec.status == "completed" else (live_snap["partial_text"] if live_snap else (snap.get("reply") or ""))
        snap_payload = {
            "turn_id": turn_id, "client_message_id": rec.idempotency_key, "phase": rec.status,
            "user_message_id": snap.get("user_message_id") or rec.resource_id,
            "assistant_message_id": snap.get("assistant_message_id"), "task_id": task_id,
            "task_phase": snap.get("task_phase"), "reply": reply_val,
            "error_code": snap.get("error_code"), "error_message": snap.get("error_message"),
            "latest_event_id": latest_id, "history_available": history_available, "reset": expired is not None,
        }
        snap_env = build_event_envelope(
            event_type="turn.snapshot", project_id=project_id, session_id=session_id, turn_id=turn_id,
            task_id=task_id, sequence=latest_id, persisted=False, cursor=None, correlation_id=corr, payload=snap_payload,
        )
        frames.append(format_sse_event("turn.snapshot", snap_env, event_id=latest_id))

        for ev in query_turn_persisted_events(db, project_id=project_id, session_id=session_id, turn_id=turn_id, after_id=cursor, limit=500):
            seen_ids.add(ev.id)
            cursor = max(cursor, ev.id)
            frames.append(format_sse_frame(ev))
        if rec.status in TERMINAL_TURN_STATUSES:
            frames.append(_build_terminal_reconnect_frame(rec, session_id=session_id, cursor=cursor))
        return frames, cursor, seen_ids, rec.status


async def _stream_local_turn_live(
    live_exec: TurnExecution,
    channel: ObserverChannel,
    emitter: TurnSseEmitter,
    *,
    project_id: int,
    session_id: int,
    turn_id: int,
    cursor: int,
    seen_ids: set[int],
    heartbeat_seconds: float,
) -> AsyncIterator[str]:
    while True:
        live = await channel.get(timeout=heartbeat_seconds)
        if live is None:
            if live_exec.finished.is_set():
                break
            yield emitter.frame("stream.heartbeat", "stream.heartbeat", {"server_time": datetime.now(UTC).isoformat()})
            continue
        if live.persisted_id is not None:
            if live.persisted_id in seen_ids or live.persisted_id <= cursor:
                continue
            seen_ids.add(live.persisted_id)
            cursor = max(cursor, live.persisted_id)
            emitter.last_persisted_id = cursor
        yield live.sse_text
        if live.is_terminal:
            return
    tail_frames, _, _, _ = await asyncio.to_thread(
        _load_turn_reconnect_bootstrap, project_id, session_id, turn_id, cursor, None
    )
    for frame in tail_frames:
        if "\nevent: done" in frame or "\nevent: error" in frame or frame.startswith(("event: done", "event: error")):
            yield frame


async def _stream_polled_turn_live(
    emitter: TurnSseEmitter,
    *,
    project_id: int,
    session_id: int,
    turn_id: int,
    cursor: int,
    seen_ids: set[int],
    heartbeat_seconds: float,
    poll_interval: float,
    max_seconds: float,
) -> AsyncIterator[str]:
    elapsed, since_hb = 0.0, 0.0
    while elapsed < max_seconds:
        with SessionLocal() as db:
            for ev in query_turn_persisted_events(db, project_id=project_id, session_id=session_id, turn_id=turn_id, after_id=cursor, limit=200):
                if ev.id not in seen_ids:
                    seen_ids.add(ev.id)
                    cursor = max(cursor, ev.id)
                    emitter.last_persisted_id = cursor
                    since_hb = 0.0
                    yield format_sse_frame(ev)
            rec = db.get(SuperAgentIdempotencyRecord, turn_id)
            if rec is None or rec.status in TERMINAL_TURN_STATUSES:
                if rec is not None:
                    yield _build_terminal_reconnect_frame(rec, session_id=session_id, cursor=cursor)
                return
        if since_hb >= heartbeat_seconds:
            since_hb = 0.0
            yield emitter.frame("stream.heartbeat", "stream.heartbeat", {"server_time": datetime.now(UTC).isoformat()})
        await asyncio.sleep(poll_interval)
        elapsed += poll_interval
        since_hb += poll_interval


async def stream_turn_reconnect_sse(
    project_id: int,
    session_id: int,
    turn_id: int,
    client_message_id: str,
    *,
    after_id: int = 0,
    heartbeat_seconds: float = 15.0,
    poll_interval: float = 0.2,
    max_seconds: float = 300.0,
) -> AsyncIterator[str]:
    """轮次游标断线重连 SSE 流：支持快照重置、游标去重续接与多观察者并发订阅。"""
    _ = client_message_id
    loop = asyncio.get_running_loop()
    live_exec = conversation_turn_hub.get_latest(turn_id)
    channel = live_exec.subscribe(loop, replay_recent=False) if (live_exec is not None and not live_exec.finished.is_set()) else None
    emitter = TurnSseEmitter(project_id=project_id, session_id=session_id, turn_id=turn_id)
    try:
        frames, cursor, seen_ids, phase = await asyncio.to_thread(
            _load_turn_reconnect_bootstrap, project_id, session_id, turn_id, max(0, int(after_id)), live_exec
        )
        emitter.last_persisted_id = cursor
        for frame in frames:
            yield frame
        if phase in TERMINAL_TURN_STATUSES:
            return
        if live_exec is not None and channel is not None:
            async for frame in _stream_local_turn_live(
                live_exec, channel, emitter,
                project_id=project_id, session_id=session_id, turn_id=turn_id,
                cursor=cursor, seen_ids=seen_ids, heartbeat_seconds=heartbeat_seconds,
            ):
                yield frame
            return
        async for frame in _stream_polled_turn_live(
            emitter, project_id=project_id, session_id=session_id, turn_id=turn_id,
            cursor=cursor, seen_ids=seen_ids, heartbeat_seconds=heartbeat_seconds,
            poll_interval=poll_interval, max_seconds=max_seconds,
        ):
            yield frame
    finally:
        if live_exec is not None and channel is not None:
            live_exec.unsubscribe(channel)
