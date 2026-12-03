"""SuperAgent 统一持久会话 REST 与 SSE 流式子路由。"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.conversation_recovery import renew_conversation_turn_lease
from app.modules.agents.conversation_service import (
    accept_conversation_turn_with_lease,
    create_conversation,
    get_conversation_detail,
    get_conversation_turn_status,
    list_conversation_messages,
    list_conversations,
    send_conversation_message,
    update_conversation,
)
from app.modules.agents.role_runtime import RoleStream

conversation_router = APIRouter()


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    page_context: dict[str, Any] | None = None
    pinned_context: dict[str, Any] | None = None


class ConversationUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    status: Literal["active", "archived"] | None = None
    pinned_context: dict[str, Any] | None = None
    expected_revision: int | None = None


class ConversationMessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    mode: Literal["auto", "direct", "execute", "plan_first"] = "auto"
    page_context: dict[str, Any] | None = None
    team_id: int | None = None
    role_model_ids: dict[Literal["supervisor", "planner", "worker", "reviewer"], int] = Field(default_factory=dict)
    max_concurrency: int | None = Field(default=None, ge=1, le=16)
    token_budget: int | None = Field(default=None, ge=1024, le=2000000)
    cost_budget_usd: float | None = Field(default=None, ge=0.0, le=1000.0)
    idempotency_key: str | None = Field(default=None, max_length=80)
    client_message_id: str | None = Field(default=None, max_length=120)


def _sse_frame(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _stream_conversation_reply(
    auth: AuthContext,
    project_id: int,
    session_id: int,
    payload: dict[str, Any],
    *,
    accepted_turn: tuple[int, str, int, str],
    replayed: dict[str, Any] | None,
) -> AsyncIterator[str]:
    turn_id, client_msg_id, user_msg_id, attempt_token = accepted_turn
    if replayed is not None:
        yield _sse_frame("accepted", {"client_message_id": client_msg_id, "user_message_id": user_msg_id, "phase": replayed.get("turn_phase", "completed"), "idempotent_reused": True})
        if replayed.get("reply"):
            yield _sse_frame("token", {"reply": replayed["reply"]})
        if replayed.get("task_created") and replayed.get("task_id"):
            yield _sse_frame("task_created", {"task_id": replayed["task_id"], "task_phase": replayed.get("task_phase")})
        yield _sse_frame("done", replayed)
        return

    yield _sse_frame("accepted", {"client_message_id": client_msg_id, "user_message_id": user_msg_id, "phase": "running", "idempotent_reused": False})
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    cancelled = False
    lease_lost = False
    last_renew = [0.0]

    def publish(event: str, data: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (event, data))

    def on_token(text: str) -> None:
        nonlocal cancelled, lease_lost
        now_m = loop.time()
        if attempt_token and (now_m - last_renew[0]) >= 30.0:
            last_renew[0] = now_m
            if not renew_conversation_turn_lease(turn_id, attempt_token):
                lease_lost = True
                cancelled = True
                return
        publish("token", {"reply": text})

    def worker() -> None:
        stream = RoleStream(on_reply=on_token, cancelled=lambda: cancelled)
        try:
            with SessionLocal() as db:
                result = send_conversation_message(
                    db, auth, project_id, session_id, payload=payload, stream=stream, accepted_turn=accepted_turn
                )
            if result.get("task_created") and result.get("task_id"):
                publish("task_created", {"task_id": result["task_id"], "task_phase": result.get("task_phase")})
            publish("done", result)
        except AppError as exc:
            if lease_lost and exc.code == "SESSION_CANCELLED":
                publish("error", {"code": "CONVERSATION_TURN_STALE", "message": "本轮执行租约已失效并被新请求接管，已终止过期计算"})
            else:
                publish("error", {"code": exc.code, "message": exc.message})
        except Exception as exc:  # noqa: BLE001
            publish("error", {"code": "CONVERSATION_STREAM_FAILED", "message": redact_sensitive_text(str(exc))[:500]})

    runner = asyncio.create_task(asyncio.to_thread(worker))
    try:
        while True:
            event, data = await queue.get()
            yield _sse_frame(event, data)
            if event in {"done", "error"}:
                break
    finally:
        cancelled = True
        await asyncio.gather(runner, return_exceptions=True)


@conversation_router.get("/projects/{project_id}/superagent/conversations")
def list_project_conversations(
    project_id: int,
    q: str = Query(default="", max_length=120),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return list_conversations(db, auth, project_id, q=q, include_archived=include_archived, limit=limit)


@conversation_router.post("/projects/{project_id}/superagent/conversations", status_code=status.HTTP_201_CREATED)
def create_project_conversation(
    project_id: int,
    body: ConversationCreateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return create_conversation(
        db, auth, project_id, title=body.title, page_context=body.page_context, pinned_context=body.pinned_context
    )


@conversation_router.get("/projects/{project_id}/superagent/conversations/{session_id}")
def get_project_conversation(
    project_id: int,
    session_id: int,
    before: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_conversation_detail(db, auth, project_id, session_id, before=before, limit=limit)


@conversation_router.get("/projects/{project_id}/superagent/conversations/{session_id}/messages")
def get_project_conversation_messages(
    project_id: int,
    session_id: int,
    before: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return list_conversation_messages(db, auth, project_id, session_id, before=before, limit=limit)


@conversation_router.patch("/projects/{project_id}/superagent/conversations/{session_id}")
def patch_project_conversation(
    project_id: int,
    session_id: int,
    body: ConversationUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return update_conversation(
        db,
        auth,
        project_id,
        session_id,
        title=body.title,
        status=body.status,
        pinned_context=body.pinned_context,
        expected_revision=body.expected_revision,
    )


@conversation_router.get("/projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}")
def get_project_conversation_turn(
    project_id: int,
    session_id: int,
    client_message_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_conversation_turn_status(db, auth, project_id, session_id, client_message_id)


@conversation_router.post(
    "/projects/{project_id}/superagent/conversations/{session_id}/messages/stream",
    response_class=StreamingResponse,
)
def stream_conversation_message(
    project_id: int,
    session_id: int,
    body: ConversationMessageRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    # 鉴权与消息级幂等/并发检查前置执行，404/409/422 直接返回标准 HTTP 状态码
    payload = body.model_dump()
    turn_id, client_msg_id, user_msg_id, attempt_token, replayed = accept_conversation_turn_with_lease(
        db, auth, project_id, session_id, payload=payload
    )
    return StreamingResponse(
        _stream_conversation_reply(
            auth,
            project_id,
            session_id,
            payload,
            accepted_turn=(turn_id, client_msg_id, user_msg_id, attempt_token),
            replayed=replayed,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
