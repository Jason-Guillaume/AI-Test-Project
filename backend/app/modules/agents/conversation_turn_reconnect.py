"""SuperAgent 持久会话轮次游标断线重连 SSE 生成器（E0 / E3）。

职责边界：
- 支持 `after_id` / `Last-Event-ID` 断线重连：返回当前权威状态快照再续接持久化增量事件；
- 游标超出保留窗口时发射 `cursor.expired` 与重置快照（`reset=True`）；
- 运行中轮次支持本进程多观察者实时续接及跨进程 DB 轮询续接，断连仅退订观察者，绝不取消后台轮次。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import BoundedSemaphore
from time import monotonic
from typing import Any

from fastapi.security import HTTPAuthorizationCredentials
from redis import Redis

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_event_history import (
    detect_turn_cursor_expired,
    load_owned_conversation_turn,
    query_turn_persisted_events,
    summarize_turn_event_history,
)
from app.modules.agents.conversation_reconcile import reconcile_expired_turn_record
from app.modules.agents.conversation_signal_bus import _TURN_EVENT_CHANNEL_PREFIX
from app.modules.agents.conversation_stream_hub import TurnExecution, conversation_turn_hub
from app.modules.agents.conversation_turns import (
    ACTIVE_TURN_STATUSES,
    TERMINAL_TURN_STATUSES,
    turn_operation_name,
)
from app.modules.agents.event_envelope import build_event_envelope, format_sse_event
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


_observer_slots = BoundedSemaphore(128)


@dataclass
class _Subscription:
    project_id: int
    session_id: int
    turn_id: int
    client_message_id: str
    credentials: HTTPAuthorizationCredentials
    auth: AuthContext | None = None
    checked_at: float = 0.0

    def authorize(self) -> None:
        if self.auth and monotonic() - self.checked_at < 15:
            return
        with SessionLocal() as db:
            auth = get_auth_context(self.credentials, db)
            rec = load_owned_conversation_turn(db, auth, self.project_id, self.session_id, self.client_message_id)
            if rec.id != self.turn_id:
                raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "未找到对应的消息轮次记录")
            self.auth = auth
            self.checked_at = monotonic()


class _RemoteTurnNotifier:
    """跨进程轮次 Redis PubSub 唤醒器；Redis 不可用时安全降级为自适应退避 DB 轮询。"""

    def __init__(self, turn_id: int) -> None:
        self._channel = f"{_TURN_EVENT_CHANNEL_PREFIX}{int(turn_id)}"
        self._client: Redis | None = None
        self._pubsub: Any = None

    def open(self) -> None:
        try:
            client = Redis.from_url(
                settings.REDIS_URL,
                socket_connect_timeout=0.35,
                socket_timeout=1.5,
                decode_responses=True,
            )
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(self._channel)
            self._client = client
            self._pubsub = pubsub
        except Exception:  # noqa: BLE001
            self.close()

    @property
    def connected(self) -> bool:
        return self._pubsub is not None

    def wait_once(self, timeout: float) -> bool:
        if self._pubsub is None:
            return False
        try:
            msg = self._pubsub.get_message(ignore_subscribe_messages=True, timeout=max(0.05, float(timeout)))
            return msg is not None
        except Exception:  # noqa: BLE001
            self.close()
            return False

    def close(self) -> None:
        pubsub, client = self._pubsub, self._client
        self._pubsub, self._client = None, None
        for resource in (pubsub, client):
            if resource is None:
                continue
            try:
                resource.close()
            except Exception:  # noqa: BLE001
                continue


async def _wait_remote_update(
    notifier: _RemoteTurnNotifier, *, backoff: float, max_wait: float, cap: float
) -> float:
    """等待跨进程事件唤醒或执行自适应退避，返回下一次退避间隔。"""
    wait_sec = min(backoff, max(0.05, max_wait))
    if notifier.connected:
        woke = await asyncio.to_thread(notifier.wait_once, wait_sec)
        return backoff if woke else min(backoff * 2.0, cap)
    await asyncio.sleep(wait_sec)
    return min(backoff * 2.0, cap)


def _load_turn_reconnect_bootstrap(
    project_id: int, session_id: int, turn_id: int, cursor: int, live_exec: TurnExecution | None
) -> tuple[list[str], int]:
    """加载轮次权威快照、检测过期游标并重放持久增量帧。"""
    frames: list[str] = []
    now = datetime.now(UTC)
    with SessionLocal() as db:
        rec = db.get(SuperAgentIdempotencyRecord, turn_id)
        if rec is None or rec.project_id != project_id or rec.operation != turn_operation_name(session_id):
            err = {"code": "CONVERSATION_TURN_NOT_FOUND", "message": "未找到对应的消息轮次记录", "recoverable": False}
            env = build_event_envelope(
                event_type="stream.error", project_id=project_id, session_id=session_id,
                turn_id=turn_id, sequence=cursor, payload=err, compat_fields=err,
            )
            return [format_sse_event("error", env, event_id=cursor)], cursor
        if rec.status in ACTIVE_TURN_STATUSES and live_exec is None and (rec.lease_expires_at is None or rec.lease_expires_at <= now):
            reconcile_expired_turn_record(db, rec, session_id=session_id, allow_single_takeover=False)
            db.refresh(rec)

        snap = dict(rec.response_json or {})
        live_snap = live_exec.snapshot() if live_exec is not None else None
        task_id = snap.get("task_id") if isinstance(snap.get("task_id"), int) else None
        scope = dict(
            project_id=project_id, session_id=session_id, turn_id=turn_id,
            task_id=task_id, include_task_events=True,
        )
        latest_id, history_available = summarize_turn_event_history(db, **scope)
        expired = detect_turn_cursor_expired(db, **scope, after_id=cursor)
        corr = f"corr_{session_id}_{turn_id}"
        if expired is not None:
            exp_id = int(expired["latest_event_id"])
            exp_env = build_event_envelope(
                event_type="cursor.expired", project_id=project_id, session_id=session_id, turn_id=turn_id,
                task_id=task_id, sequence=exp_id, persisted=False, cursor=None, correlation_id=corr, payload=expired,
            )
            frames.append(format_sse_event("cursor.expired", exp_env, event_id=0))
            cursor = 0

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
        frames.append(format_sse_event("turn.snapshot", snap_env))

        return frames, cursor


def _read_page(sub: _Subscription, cursor: int) -> tuple[list[str], int, bool, bool]:
    """先观察终态再冻结终点。返回帧前释放连接，不跨网络等待持有事务。"""
    sub.authorize()
    with SessionLocal() as db:
        rec = db.get(SuperAgentIdempotencyRecord, sub.turn_id)
        if rec is None or rec.project_id != sub.project_id or rec.operation != turn_operation_name(sub.session_id):
            raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "轮次不存在")
        snap = dict(rec.response_json or {})
        task_id = snap.get("task_id") if isinstance(snap.get("task_id"), int) else None
        scope = dict(
            project_id=sub.project_id, session_id=sub.session_id, turn_id=sub.turn_id,
            task_id=task_id, include_task_events=True,
        )
        terminal = rec.status in TERMINAL_TURN_STATUSES
        high_water = summarize_turn_event_history(db, **scope)[0] if terminal else None
        rows = query_turn_persisted_events(db, **scope, after_id=cursor, through_id=high_water, limit=200)
        frames = [format_sse_frame(ev) for ev in rows]
        cursor = rows[-1].id if rows else cursor
        done = terminal and cursor >= high_water
        if done:
            frames.append(_build_terminal_reconnect_frame(rec, session_id=sub.session_id, cursor=cursor))
        return frames, cursor, done, len(rows) == 200


async def _consume_live_channel(
    channel: Any, *, cursor: int, timeout: float
) -> tuple[bool, str | None]:
    """消费本进程实时观察通道单帧：优先检测里程碑溢出标志，仅透传瞬态帧。"""
    live = await channel.get(timeout=timeout)
    overflowed = channel.needs_replay
    if overflowed:
        channel.needs_replay = False
    read_page = overflowed or live is None or live.is_terminal or (live.persisted_id or 0) > cursor
    ephemeral_frame = (
        format_sse_event(live.event_name, live.envelope)
        if live and not live.is_terminal and live.persisted_id is None
        else None
    )
    return read_page, ephemeral_frame


async def _close_observer(
    live_exec: TurnExecution | None, channel: Any, notifier: _RemoteTurnNotifier | None
) -> None:
    """释放本进程观察者订阅、跨进程 Redis 唤醒器与并发槽位。"""
    if live_exec and channel:
        live_exec.unsubscribe(channel)
    if notifier is not None:
        await asyncio.to_thread(notifier.close)
    _observer_slots.release()


async def stream_turn_reconnect_sse(
    project_id: int,
    session_id: int,
    turn_id: int,
    client_message_id: str,
    *,
    credentials: HTTPAuthorizationCredentials,
    after_id: int = 0,
    heartbeat_seconds: float = 15.0,
    poll_interval: float = 0.2,
    max_seconds: float = 300.0,
) -> AsyncIterator[str]:
    """观察者通道只传递临时帧及唤醒信号，持久事件始终按数据库游标回放。"""
    if not _observer_slots.acquire(blocking=False):
        yield format_sse_event("error", {"code": "STREAM_INTERRUPTED", "message": "观察连接已满，请稍后重试"})
        return
    sub = _Subscription(project_id, session_id, turn_id, client_message_id, credentials)
    live_exec = conversation_turn_hub.get_latest(turn_id)
    channel = live_exec.subscribe(asyncio.get_running_loop(), replay_recent=False) if (live_exec and not live_exec.finished.is_set()) else None
    notifier = _RemoteTurnNotifier(turn_id) if channel is None else None
    try:
        if notifier is not None:
            await asyncio.to_thread(notifier.open)
        await asyncio.to_thread(sub.authorize)
        frames, cursor = await asyncio.to_thread(
            _load_turn_reconnect_bootstrap, project_id, session_id, turn_id, max(0, after_id), live_exec
        )
        for frame in frames:
            yield frame
        deadline, heartbeat = monotonic() + max_seconds, monotonic() + heartbeat_seconds
        remote_backoff, backoff_cap = poll_interval, max(poll_interval, min(1.0, heartbeat_seconds))
        read_page = True
        while monotonic() < deadline:
            if read_page:
                frames, cursor, done, more = await asyncio.to_thread(_read_page, sub, cursor)
                remote_backoff = poll_interval if frames else remote_backoff
                for frame in frames:
                    if monotonic() - sub.checked_at >= 15:
                        await asyncio.to_thread(sub.authorize)
                    yield frame
                if done:
                    return
                if more:
                    continue
            if monotonic() >= heartbeat:
                await asyncio.to_thread(sub.authorize)
                yield format_sse_event("stream.heartbeat", {"server_time": datetime.now(UTC).isoformat()})
                heartbeat = monotonic() + heartbeat_seconds
            if channel is None:
                assert notifier is not None
                remote_backoff = await _wait_remote_update(
                    notifier, backoff=remote_backoff, max_wait=heartbeat - monotonic(), cap=backoff_cap
                )
                read_page = True
                continue
            read_page, ephemeral_frame = await _consume_live_channel(
                channel, cursor=cursor, timeout=min(heartbeat_seconds, 1.0)
            )
            if ephemeral_frame is not None:
                yield ephemeral_frame
        yield format_sse_event("stream.reconnect", {"after_id": cursor})
    except AppError as exc:
        yield format_sse_event("error", {"code": exc.code, "message": exc.message})
    finally:
        await _close_observer(live_exec, channel, notifier)
