"""SuperAgent 统一持久会话 REST 与实时 SSE 流式子路由。

提供：
- 统一事件信封 v1.0 的实时对话 SSE 流（命令受理与后台执行解耦，SSE 断连仅释放订阅，独立 15s 心跳 + 独立 30s 租约续期）；
- 轮次游标断线重连 SSE 流（`GET .../turns/{client_message_id}/events/stream`，支持 `after_id` / `Last-Event-ID` 与快照重置）；
- 会话/轮次持久化活动历史查询接口（`GET .../events` 与 `GET .../turns/{client_message_id}/events`）；
- 停止回复端点（`POST .../turns/{client_message_id}/cancel`）；
- 服务端分页历史会话端点（`GET .../conversations/paged`，并保持旧版 `/conversations` 兼容）。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, bearer_scheme, get_auth_context
from app.modules.agents.conversation_event_history import (
    get_conversation_events_history,
    get_conversation_turn_events_history,
    load_owned_conversation_turn,
)
from app.modules.agents.conversation_recovery import (
    cancel_conversation_turn,
    renew_conversation_turn_lease,
)
from app.modules.agents.conversation_service import (
    accept_conversation_turn_with_lease,
    create_conversation,
    get_conversation_detail,
    get_conversation_turn_status,
    list_conversation_messages,
    list_conversations,
    list_conversations_paged,
    update_conversation,
)
from app.modules.agents.conversation_stream_hub import conversation_turn_hub
from app.modules.agents.conversation_turn_reconnect import stream_turn_reconnect_sse
from app.modules.agents.event_envelope import TurnSseEmitter, iter_replayed_turn_frames
from app.modules.agents.event_store import parse_event_cursor
from app.modules.agents.workspace_schemas import ConversationPageOut, ConversationTurnCancelOut

conversation_router = APIRouter()

# 独立心跳与后台租约续期间隔（允许单测覆盖缩短验证）
CONVERSATION_HEARTBEAT_SECONDS = 15.0
CONVERSATION_LEASE_RENEW_INTERVAL_SECONDS = 30.0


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


async def _stream_conversation_reply(
    auth: AuthContext,
    project_id: int,
    session_id: int,
    payload: dict[str, Any],
    *,
    accepted_turn: tuple[int, str, int, str],
    replayed: dict[str, Any] | None,
) -> AsyncIterator[str]:
    turn_id, client_msg_id, user_msg_id, _attempt_token = accepted_turn
    emitter = TurnSseEmitter(project_id=project_id, session_id=session_id, turn_id=turn_id)
    if replayed is not None:
        for frame in iter_replayed_turn_frames(emitter, client_msg_id=client_msg_id, user_msg_id=user_msg_id, replayed=replayed):
            yield frame
        return

    execution = conversation_turn_hub.ensure_started(
        auth,
        project_id,
        session_id,
        payload,
        accepted_turn,
        lease_renew_interval=CONVERSATION_LEASE_RENEW_INTERVAL_SECONDS,
        renew_lease_fn=renew_conversation_turn_lease,
    )
    loop = asyncio.get_running_loop()
    channel = execution.subscribe(loop, replay_recent=True)
    try:
        while True:
            live = await channel.get(timeout=CONVERSATION_HEARTBEAT_SECONDS)
            if channel.needs_replay:
                yield emitter.frame("error", "stream.error", {"code": "STREAM_INTERRUPTED", "message": "正在恢复活动记录"})
                break
            if live is None and execution.finished.is_set():
                # 超时和发布可能同时发生，退出前取走刚入队的终态帧。
                live = channel.pop_nowait()
                if live is None:
                    break
            if live is None:
                yield emitter.frame("stream.heartbeat", "stream.heartbeat", {"server_time": datetime.now(UTC).isoformat()})
                continue
            if live.persisted_id is not None:
                emitter.last_persisted_id = max(emitter.last_persisted_id, live.persisted_id)
            yield live.sse_text
            if live.is_terminal:
                break
    finally:
        # E0 核心不变量：SSE 观察者断连仅释放自身订阅，绝不取消后台轮次或停止租约续期
        execution.unsubscribe(channel)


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


@conversation_router.get("/projects/{project_id}/superagent/conversations/paged", response_model=ConversationPageOut)
def list_project_conversations_paged(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    keyword: str = Query(default="", max_length=120),
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """服务端分页拉取项目下当前用户的历史会话（返回真实 total 与页码元数据）。"""
    return list_conversations_paged(
        db, auth, project_id, page=page, page_size=page_size, keyword=keyword, include_archived=include_archived
    )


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


@conversation_router.get("/projects/{project_id}/superagent/conversations/{session_id}/events")
def get_project_conversation_events(
    project_id: int,
    session_id: int,
    turn_id: int | None = Query(default=None, ge=1),
    client_message_id: str | None = Query(default=None, max_length=120),
    include_task_events: bool = Query(default=True),
    after_id: int = Query(default=0, ge=0),
    before_id: int | None = Query(default=None, ge=1, le=2147483647),
    before_turn_id: int | None = Query(default=None, ge=1, le=2147483647),
    limit: int = Query(default=200, ge=1, le=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """查询会话级或指定轮次的持久化活动时间线（带项目与归属权限校验，旧轮次返回 history_available=false）。"""
    return get_conversation_events_history(
        db,
        auth,
        project_id,
        session_id,
        turn_id=turn_id,
        client_message_id=client_message_id,
        include_task_events=include_task_events,
        after_id=after_id,
        before_id=before_id,
        before_turn_id=before_turn_id,
        limit=limit,
    )


@conversation_router.patch("/projects/{project_id}/superagent/conversations/{session_id}")
def patch_project_conversation(
    project_id: int,
    session_id: int,
    body: ConversationUpdateRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return update_conversation(
        db, auth, project_id, session_id,
        title=body.title, status=body.status, pinned_context=body.pinned_context, expected_revision=body.expected_revision,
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


@conversation_router.get("/projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}/events")
def get_project_conversation_turn_events(
    project_id: int,
    session_id: int,
    client_message_id: str,
    include_task_events: bool = Query(default=True),
    after_id: int = Query(default=0, ge=0),
    before_id: int | None = Query(default=None, ge=1, le=2147483647),
    limit: int = Query(default=200, ge=1, le=500),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """按轮次查询持久化事件投影，缺少持久化事件的旧轮次明确返回 history_available=false。"""
    return get_conversation_turn_events_history(
        db,
        auth,
        project_id,
        session_id,
        client_message_id,
        include_task_events=include_task_events,
        after_id=after_id,
        before_id=before_id,
        limit=limit,
    )


@conversation_router.get(
    "/projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}/events/stream",
    response_class=StreamingResponse,
)
def stream_project_conversation_turn_events(
    project_id: int,
    session_id: int,
    client_message_id: str,
    after_id: int = Query(default=0, ge=0),
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """轮次断线游标重连 SSE 流：返回当前状态快照并续接增量事件，游标过期触发快照重置。"""
    rec = load_owned_conversation_turn(db, auth, project_id, session_id, client_message_id)
    turn_id, key = rec.id, rec.idempotency_key
    db.close()
    cursor = max(after_id, parse_event_cursor(last_event_id))
    return StreamingResponse(
        stream_turn_reconnect_sse(
            project_id,
            session_id,
            turn_id,
            key,
            credentials=credentials,
            after_id=cursor,
            heartbeat_seconds=CONVERSATION_HEARTBEAT_SECONDS,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@conversation_router.post(
    "/projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}/cancel",
    response_model=ConversationTurnCancelOut,
)
def cancel_project_conversation_turn(
    project_id: int,
    session_id: int,
    client_message_id: str,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """停止指定会话轮次的实时回复，仅中止当前模型/工具调用且不影响已提交任务。"""
    return cancel_conversation_turn(db, auth, project_id, session_id, client_message_id)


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
    # 立即释放请求级 DB 会话，避免在 SSE 流式输出期间长占数据库连接
    db.close()
    return StreamingResponse(
        _stream_conversation_reply(
            auth, project_id, session_id, payload,
            accepted_turn=(turn_id, client_msg_id, user_msg_id, attempt_token),
            replayed=replayed,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
