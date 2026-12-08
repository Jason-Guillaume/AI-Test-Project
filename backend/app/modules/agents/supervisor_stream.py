"""单轮 Supervisor 对话 SSE（统一事件信封 v1.0），连接取消仅影响该轮模型调用。"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.event_envelope import build_event_envelope, format_sse_event
from app.modules.agents.role_runtime import RoleStream
from app.modules.agents.task_orchestrator import TaskOrchestrator

logger = logging.getLogger(__name__)
SUPERVISOR_HEARTBEAT_SECONDS = 15.0


def _build_supervisor_frame(
    *, kind: str, event_type: str, project_id: int, task_id: int, sequence: int,
    correlation_id: str, payload: dict[str, Any], compat_fields: dict[str, Any] | None = None,
    session_id: int | None = None, attempt_id: str | None = None,
) -> str:
    envelope = build_event_envelope(
        event_type=event_type, project_id=project_id, task_id=task_id, session_id=session_id,
        sequence=sequence, attempt_id=attempt_id, correlation_id=correlation_id,
        payload=payload, compat_fields=compat_fields,
    )
    return format_sse_event(kind, envelope, event_id=sequence, event_first=True)


def _execute_supervisor_worker(
    auth: AuthContext, project_id: int, task_id: int, message: str, page_context: dict[str, Any] | None,
    *, stop: threading.Event, publish: Callable[[str, str, dict[str, Any], dict[str, Any] | None], None],
) -> None:
    """在工作线程中执行单轮任务内 Supervisor 对话，并推送统一增量事件。"""
    def on_delta(delta_payload: dict[str, Any]) -> None:
        text = str(delta_payload.get("delta_text") or delta_payload.get("cumulative_text") or "")
        publish("delta", "session.message.delta", delta_payload, {"text": text})

    try:
        with SessionLocal() as db:
            stream = RoleStream(
                on_reply=lambda text: publish(
                    "delta", "session.message.delta",
                    {"delivery_mode": "cumulative", "delta_text": "", "cumulative_text": text, "part_index": 0, "content_seq": 0},
                    {"text": text},
                ),
                cancelled=stop.is_set,
                on_event=lambda ev_type, ev_payload: publish(ev_type, ev_type, ev_payload, None),
                on_delta=on_delta,
                attempt_prefix=f"task-{task_id}",
            )
            result = TaskOrchestrator.chat_with_supervisor(
                db, auth, project_id, task_id, message=message, page_context=page_context, stream=stream
            )
            completed_payload = {
                "delivery_mode": "snapshot",
                "message_id": result.get("message_id"),
                "role": "assistant",
                "cumulative_text": result.get("reply") or "",
                "intent": result.get("intent") or "answer",
                "routing": result.get("routing"),
            }
            publish("completed", "session.message.completed", completed_payload, result)
    except AppError as exc:
        err = {"code": exc.code, "message": exc.message, "recoverable": exc.status_code >= 500}
        publish("error", "stream.error", err, err)
    except Exception:  # noqa: BLE001
        logger.exception("Supervisor 对话流执行失败")
        err = {"code": "SUPERVISOR_STREAM_ERROR", "message": "模型对话中断，请重试", "recoverable": True}
        publish("error", "stream.error", err, err)


async def stream_supervisor(
    auth: AuthContext, project_id: int, task_id: int, message: str, page_context: dict[str, Any] | None,
) -> AsyncIterator[str]:
    """执行单轮任务内 Supervisor 对话并实时输出统一信封 SSE 帧与 15s 心跳。"""
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[tuple[str, str, dict[str, Any], dict[str, Any] | None]] = asyncio.Queue()
    stop = threading.Event()
    correlation_id = f"task-chat-{task_id}"

    def publish(kind: str, event_type: str, payload: dict[str, Any], compat: dict[str, Any] | None = None) -> None:
        if not stop.is_set():
            loop.call_soon_threadsafe(events.put_nowait, (kind, event_type, payload, compat))

    work = asyncio.create_task(
        asyncio.to_thread(_execute_supervisor_worker, auth, project_id, task_id, message, page_context, stop=stop, publish=publish)
    )
    seq = 0
    try:
        yield ": connected\n\n"
        while True:
            try:
                kind, event_type, payload, compat = await asyncio.wait_for(events.get(), timeout=SUPERVISOR_HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            seq += 1
            attempt_id = str(payload.get("attempt_id")) if isinstance(payload.get("attempt_id"), str) else None
            session_id = compat.get("session_id") if isinstance(compat, dict) and isinstance(compat.get("session_id"), int) else None
            yield _build_supervisor_frame(
                kind=kind, event_type=event_type, project_id=project_id, task_id=task_id, sequence=seq,
                correlation_id=correlation_id, payload=payload, compat_fields=compat,
                session_id=session_id, attempt_id=attempt_id,
            )
            if kind in {"completed", "error"}:
                return
    finally:
        stop.set()
        if not work.done():
            work.cancel()
