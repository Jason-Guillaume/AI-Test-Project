"""SuperAgent 统一持久会话 REST 与实时 SSE 流式子路由。

提供：
- 统一事件信封 v1.0 的实时对话 SSE 流（独立 15s 心跳 + 独立 30s 后台租约续期循环）；
- 停止回复端点（`POST .../turns/{client_message_id}/cancel`）；
- 服务端分页历史会话端点（`GET .../conversations/paged`，并保持旧版 `/conversations` 兼容）。
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.deps import AuthContext, get_auth_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.conversation_recovery import (
    cancel_conversation_turn,
    clear_turn_cancelled,
    is_turn_cancelled,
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
    send_conversation_message,
    update_conversation,
)
from app.modules.agents.event_envelope import TurnSseEmitter, iter_replayed_turn_frames
from app.modules.agents.role_runtime import RoleStream
from app.modules.agents.toolset_builder import clear_session_cancelled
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


@dataclass
class _TurnRuntimeFlags:
    """跨工作线程与后台租约续期协程共享的取消/租约失活状态。"""

    turn_id: int
    cancelled: bool = False
    lease_lost: bool = False

    def is_stopped(self) -> bool:
        return self.cancelled or is_turn_cancelled(self.turn_id)


def _run_turn_worker(
    auth: AuthContext,
    project_id: int,
    session_id: int,
    payload: dict[str, Any],
    accepted_turn: tuple[int, str, int, str],
    *,
    flags: _TurnRuntimeFlags,
    publish: Callable[[str, str, dict[str, Any], dict[str, Any] | None], None],
    on_finished: Callable[[], None],
) -> None:
    """在工作线程中执行单轮对话并推送实时增量/里程碑/完成或错误事件。"""
    turn_id = accepted_turn[0]
    stream = RoleStream(
        on_reply=lambda text: publish(
            "session.message.delta",
            "session.message.delta",
            {"delivery_mode": "cumulative", "delta_text": "", "cumulative_text": text, "part_index": 0, "content_seq": 0},
            None,
        ),
        cancelled=flags.is_stopped,
        on_event=lambda ev_type, ev_payload: publish(ev_type, ev_type, ev_payload, None),
        on_delta=lambda delta_payload: publish("session.message.delta", "session.message.delta", delta_payload, None),
        turn_id=turn_id,
        attempt_prefix=f"turn-{turn_id}",
    )
    try:
        with SessionLocal() as db:
            result = send_conversation_message(
                db, auth, project_id, session_id, payload=payload, stream=stream, accepted_turn=accepted_turn
            )
        if result.get("task_created") and result.get("task_id"):
            task_info = {"task_id": result["task_id"], "task_phase": result.get("task_phase")}
            publish("task_created", "task.created", task_info, task_info)
        publish(
            "done",
            "stream.done",
            {"turn_id": turn_id, "task_id": result.get("task_id"), "phase": result.get("turn_phase", "completed")},
            result,
        )
    except AppError as exc:
        if flags.lease_lost and exc.code == "SESSION_CANCELLED" and not is_turn_cancelled(turn_id):
            err = {"code": "CONVERSATION_TURN_STALE", "message": "本轮执行租约已失效并被新请求接管，已终止过期计算", "recoverable": False}
        else:
            err = {"code": exc.code, "message": exc.message, "recoverable": exc.status_code >= 500}
        publish("error", "stream.error", err, err)
    except Exception as exc:  # noqa: BLE001
        err = {"code": "CONVERSATION_STREAM_FAILED", "message": redact_sensitive_text(str(exc))[:500], "recoverable": True}
        publish("error", "stream.error", err, err)
    finally:
        on_finished()


async def _run_lease_renewal_loop(
    turn_id: int, attempt_token: str, flags: _TurnRuntimeFlags, runner_done: asyncio.Event
) -> None:
    """独立后台租约续期循环：静默模型推理或长耗时工具调用期间每 30 秒续期。"""
    if not attempt_token:
        return
    while not runner_done.is_set():
        try:
            await asyncio.wait_for(runner_done.wait(), timeout=CONVERSATION_LEASE_RENEW_INTERVAL_SECONDS)
            return
        except TimeoutError:
            if runner_done.is_set() or flags.is_stopped():
                return
            ok = await asyncio.to_thread(renew_conversation_turn_lease, turn_id, attempt_token)
            if not ok:
                if not is_turn_cancelled(turn_id):
                    flags.lease_lost = True
                flags.cancelled = True
                return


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
    emitter = TurnSseEmitter(project_id=project_id, session_id=session_id, turn_id=turn_id)
    if replayed is not None:
        for frame in iter_replayed_turn_frames(emitter, client_msg_id=client_msg_id, user_msg_id=user_msg_id, replayed=replayed):
            yield frame
        return

    clear_turn_cancelled(turn_id)
    clear_session_cancelled(session_id)
    accepted = {"client_message_id": client_msg_id, "user_message_id": user_msg_id, "phase": "running", "idempotent_reused": False}
    yield emitter.frame("accepted", "turn.accepted", accepted, compat_fields=accepted)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, str, dict[str, Any], dict[str, Any] | None]] = asyncio.Queue()
    flags = _TurnRuntimeFlags(turn_id=turn_id)
    runner_done = asyncio.Event()

    def publish(ev_name: str, ev_type: str, data: dict[str, Any], compat: dict[str, Any] | None = None) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (ev_name, ev_type, data, compat))

    runner = asyncio.create_task(
        asyncio.to_thread(
            _run_turn_worker, auth, project_id, session_id, payload, accepted_turn,
            flags=flags, publish=publish, on_finished=lambda: loop.call_soon_threadsafe(runner_done.set),
        )
    )
    lease_task = asyncio.create_task(_run_lease_renewal_loop(turn_id, attempt_token, flags, runner_done))
    try:
        while True:
            try:
                ev_name, ev_type, ev_data, compat = await asyncio.wait_for(queue.get(), timeout=CONVERSATION_HEARTBEAT_SECONDS)
            except TimeoutError:
                yield emitter.frame("stream.heartbeat", "stream.heartbeat", {"server_time": datetime.now(UTC).isoformat()})
                continue
            ev_task_id = ev_data.get("task_id") if isinstance(ev_data.get("task_id"), int) else None
            ev_attempt_id = ev_data.get("attempt_id") if isinstance(ev_data.get("attempt_id"), str) else None
            yield emitter.frame(ev_name, ev_type, ev_data, compat_fields=compat, task_id=ev_task_id, attempt_id=ev_attempt_id)
            if ev_name in {"done", "error"}:
                break
    finally:
        flags.cancelled = True
        runner_done.set()
        lease_task.cancel()
        await asyncio.gather(lease_task, runner, return_exceptions=True)
        clear_turn_cancelled(turn_id)
        clear_session_cancelled(session_id)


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
    return StreamingResponse(
        _stream_conversation_reply(
            auth, project_id, session_id, payload,
            accepted_turn=(turn_id, client_msg_id, user_msg_id, attempt_token),
            replayed=replayed,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
