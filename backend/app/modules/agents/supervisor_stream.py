"""单轮 Supervisor 对话 SSE，连接取消仅影响该轮模型调用。"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import AsyncIterator
from typing import Any

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.role_runtime import RoleStream
from app.modules.agents.task_orchestrator import TaskOrchestrator

logger = logging.getLogger(__name__)


async def stream_supervisor(
    auth: AuthContext, project_id: int, task_id: int, message: str, page_context: dict[str, Any] | None,
) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    events: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    stop = threading.Event()

    def publish(kind: str, payload: dict[str, Any]) -> None:
        if not stop.is_set():
            loop.call_soon_threadsafe(events.put_nowait, (kind, payload))

    def run() -> None:
        try:
            with SessionLocal() as db:
                stream = RoleStream(lambda text: publish("delta", {"text": text}), stop.is_set)
                result = TaskOrchestrator.chat_with_supervisor(
                    db, auth, project_id, task_id, message=message, page_context=page_context, stream=stream,
                )
                publish("completed", result)
        except AppError as exc:
            publish("error", {"code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001
            logger.exception("Supervisor 对话流执行失败")
            publish("error", {"code": "SUPERVISOR_STREAM_ERROR", "message": "模型对话中断，请重试"})

    work = asyncio.create_task(asyncio.to_thread(run))
    try:
        yield ": connected\n\n"
        while True:
            try:
                kind, payload = await asyncio.wait_for(events.get(), timeout=12)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if kind != "delta":
                return
    finally:
        stop.set()
        if not work.done():
            work.cancel()
