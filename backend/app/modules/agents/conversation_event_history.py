"""SuperAgent 会话/轮次持久化活动历史查询服务（E3）。

核心不变量：
- 严格按 `(project_id, user_id, session_id, turn_id)` 隔离查询，拒绝跨项目、跨用户与跨轮次重放；
- 区分持久化里程碑事件与瞬态 delta/心跳；对缺少持久化事件的旧轮次明确返回 `history_available=False`，绝不伪造活动；
- 为轮次游标断线重连提供统一的有界事件查询与游标过期检测函数。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.modules.agents.closure_models import SuperAgentIdempotencyRecord
from app.modules.agents.conversation_turns import turn_operation_name
from app.modules.agents.event_envelope import EPHEMERAL_EVENT_TYPES
from app.modules.agents.event_store import serialize_event_envelope
from app.modules.agents.models import AgentSession
from app.modules.agents.workspace_models import SuperAgentEvent

EVENT_RETENTION_DAYS = 30


def load_owned_conversation_session(db: Session, auth: AuthContext, project_id: int, session_id: int) -> AgentSession:
    """校验项目成员权限与会话归属，跨项目或他人会话统一返回 404。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(
        select(AgentSession).where(
            AgentSession.id == session_id,
            AgentSession.project_id == project_id,
            AgentSession.user_id == auth.user_id,
        )
    )
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    return sess


def load_owned_conversation_turn(
    db: Session, auth: AuthContext, project_id: int, session_id: int, client_message_id: str
) -> SuperAgentIdempotencyRecord:
    """校验会话与轮次归属，防止跨项目/跨会话/跨轮次越权访问。"""
    load_owned_conversation_session(db, auth, project_id, session_id)
    rec = db.scalar(
        select(SuperAgentIdempotencyRecord).where(
            SuperAgentIdempotencyRecord.project_id == project_id,
            SuperAgentIdempotencyRecord.actor_user_id == auth.user_id,
            SuperAgentIdempotencyRecord.operation == turn_operation_name(session_id),
            SuperAgentIdempotencyRecord.idempotency_key == client_message_id.strip()[:120],
        )
    )
    if rec is None:
        raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "未找到对应的消息轮次记录")
    return rec


def _turn_events_base_stmt(
    *,
    project_id: int,
    session_id: int,
    turn_id: int,
    task_id: int | None = None,
    include_task_events: bool = False,
) -> Any:
    turn_match = SuperAgentEvent.payload_json["turn_id"].astext == str(int(turn_id))
    scope_cond = or_(turn_match, SuperAgentEvent.task_id == int(task_id)) if (include_task_events and task_id) else turn_match
    return select(SuperAgentEvent).where(
        SuperAgentEvent.project_id == project_id,
        SuperAgentEvent.session_id == session_id,
        SuperAgentEvent.event_family.notin_(EPHEMERAL_EVENT_TYPES),
        scope_cond,
    )


def summarize_turn_event_history(
    db: Session, *, project_id: int, session_id: int, turn_id: int, task_id: int | None = None, include_task_events: bool = False
) -> tuple[int, bool]:
    """返回指定轮次的最新持久化事件 ID 及是否存在持久化活动历史。"""
    sub = _turn_events_base_stmt(
        project_id=project_id, session_id=session_id, turn_id=turn_id, task_id=task_id, include_task_events=include_task_events
    ).subquery()
    latest, count = db.execute(select(func.max(sub.c.id), func.count(sub.c.id))).one()
    return int(latest or 0), int(count or 0) > 0


def query_turn_persisted_events(
    db: Session,
    *,
    project_id: int,
    session_id: int,
    turn_id: int,
    task_id: int | None = None,
    include_task_events: bool = False,
    after_id: int = 0,
    before_id: int | None = None,
    limit: int = 200,
    through_id: int | None = None,
) -> list[SuperAgentEvent]:
    """按单调游标查询指定轮次的持久化事件（严格按项目+会话+轮次隔离）。"""
    safe_limit = min(max(int(limit), 1), 501)
    stmt = _turn_events_base_stmt(
        project_id=project_id, session_id=session_id, turn_id=turn_id, task_id=task_id, include_task_events=include_task_events
    )
    if through_id is not None:
        stmt = stmt.where(SuperAgentEvent.id <= through_id)
    if before_id is not None and int(before_id) > 0:
        rows = list(db.scalars(stmt.where(SuperAgentEvent.id < int(before_id)).order_by(SuperAgentEvent.id.desc()).limit(safe_limit)).all())
        rows.reverse()
        return rows
    return list(
        db.scalars(stmt.where(SuperAgentEvent.id > max(int(after_id), 0)).order_by(SuperAgentEvent.id.asc()).limit(safe_limit)).all()
    )


def detect_turn_cursor_expired(
    db: Session,
    *,
    project_id: int,
    session_id: int,
    turn_id: int,
    after_id: int,
    task_id: int | None = None,
    include_task_events: bool = False,
) -> dict[str, Any] | None:
    """检测轮次重连游标是否落后于保留窗口或超出最新事件 ID。"""
    requested = int(after_id)
    if requested <= 0:
        return None
    sub = _turn_events_base_stmt(
        project_id=project_id, session_id=session_id, turn_id=turn_id, task_id=task_id, include_task_events=include_task_events
    ).subquery()
    earliest, latest = db.execute(select(func.min(sub.c.id), func.max(sub.c.id))).one()
    if earliest is None or latest is None:
        return {
            "requested_after_id": requested, "earliest_available_id": 0,
            "latest_event_id": 0, "action": "snapshot_reset", "turn_id": turn_id,
        }
    if requested < int(earliest) or requested > int(latest):
        return {
            "requested_after_id": requested, "earliest_available_id": int(earliest),
            "latest_event_id": int(latest), "action": "snapshot_reset", "turn_id": turn_id,
        }
    return None


def get_conversation_turn_events_history(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    client_message_id: str,
    *,
    include_task_events: bool = True,
    after_id: int = 0,
    before_id: int | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """查询单轮对话的持久化事件投影；缺少持久化事件的旧轮次明确返回 history_available=False。"""
    rec = load_owned_conversation_turn(db, auth, project_id, session_id, client_message_id)
    snap = dict(rec.response_json or {})
    task_id = snap.get("task_id") if isinstance(snap.get("task_id"), int) else None
    sub = _turn_events_base_stmt(
        project_id=project_id, session_id=session_id, turn_id=rec.id, task_id=task_id, include_task_events=include_task_events
    ).subquery()
    earliest, latest, total_count = db.execute(select(func.min(sub.c.id), func.max(sub.c.id), func.count(sub.c.id))).one()
    history_available = int(total_count or 0) > 0
    safe_limit = min(max(int(limit), 1), 500)
    is_backward = before_id is not None and int(before_id) > 0
    rows = (
        query_turn_persisted_events(
            db, project_id=project_id, session_id=session_id, turn_id=rec.id,
            task_id=task_id, include_task_events=include_task_events,
            after_id=after_id, before_id=int(before_id) if is_backward else None, limit=safe_limit + 1,
        )
        if history_available
        else []
    )
    has_more = len(rows) > safe_limit
    page_rows = rows[-safe_limit:] if (is_backward and has_more) else rows[:safe_limit]
    next_cursor = (page_rows[0].id if is_backward else page_rows[-1].id) if (has_more and page_rows) else None
    return {
        "project_id": project_id, "session_id": session_id, "turn_id": rec.id,
        "client_message_id": rec.idempotency_key, "phase": rec.status,
        "user_message_id": snap.get("user_message_id") or rec.resource_id,
        "assistant_message_id": snap.get("assistant_message_id"),
        "task_id": task_id, "history_available": history_available,
        "history_unavailable_reason": None if history_available else "no_persisted_events",
        "retention_days": EVENT_RETENTION_DAYS,
        "earliest_event_id": int(earliest) if earliest is not None else 0,
        "latest_event_id": int(latest) if latest is not None else 0,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "items": [serialize_event_envelope(ev) for ev in page_rows],
    }


def _build_session_turn_projections(
    db: Session, *, project_id: int, actor_user_id: int, session_id: int, before_turn_id: int | None
) -> tuple[list[dict[str, Any]], int | None]:
    turns = list(
        db.scalars(
            select(SuperAgentIdempotencyRecord)
            .where(
                SuperAgentIdempotencyRecord.project_id == project_id,
                SuperAgentIdempotencyRecord.actor_user_id == actor_user_id,
                SuperAgentIdempotencyRecord.operation == turn_operation_name(session_id),
            )
            .where(SuperAgentIdempotencyRecord.id < before_turn_id if before_turn_id else True)
            .order_by(SuperAgentIdempotencyRecord.id.desc())
            .limit(101)
        ).all()
    )
    if not turns:
        return [], None
    next_cursor = turns[99].id if len(turns) > 100 else None
    turns = turns[:100][::-1]
    tid_expr = SuperAgentEvent.payload_json["turn_id"].astext
    stats_rows = db.execute(
        select(tid_expr, func.count(SuperAgentEvent.id), func.max(SuperAgentEvent.id))
        .where(
            SuperAgentEvent.project_id == project_id,
            SuperAgentEvent.session_id == session_id,
            SuperAgentEvent.event_family.notin_(EPHEMERAL_EVENT_TYPES),
            tid_expr.in_([str(t.id) for t in turns]),
        )
        .group_by(tid_expr)
    ).all()
    stats_map = {str(k): (int(cnt or 0), int(mx or 0)) for k, cnt, mx in stats_rows}
    out: list[dict[str, Any]] = []
    for rec in turns:
        snap = dict(rec.response_json or {})
        cnt, mx = stats_map.get(str(rec.id), (0, 0))
        out.append({
            "turn_id": rec.id, "client_message_id": rec.idempotency_key, "phase": rec.status,
            "user_message_id": snap.get("user_message_id") or rec.resource_id,
            "assistant_message_id": snap.get("assistant_message_id"),
            "task_id": snap.get("task_id"), "history_available": cnt > 0,
            "history_unavailable_reason": None if cnt > 0 else "no_persisted_events",
            "event_count": cnt, "latest_event_id": mx,
        })
    return out, next_cursor


def get_conversation_events_history(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    *,
    before_turn_id: int | None = None,
    turn_id: int | None = None,
    client_message_id: str | None = None,
    include_task_events: bool = True,
    after_id: int = 0,
    before_id: int | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """查询会话级（或按归属轮次过滤）持久化活动历史与各轮次可用性摘要。"""
    load_owned_conversation_session(db, auth, project_id, session_id)
    if client_message_id:
        return get_conversation_turn_events_history(
            db, auth, project_id, session_id, client_message_id,
            include_task_events=include_task_events, after_id=after_id, before_id=before_id, limit=limit,
        )
    if turn_id is not None:
        rec = db.scalar(
            select(SuperAgentIdempotencyRecord).where(
                SuperAgentIdempotencyRecord.id == int(turn_id),
                SuperAgentIdempotencyRecord.project_id == project_id,
                SuperAgentIdempotencyRecord.actor_user_id == auth.user_id,
                SuperAgentIdempotencyRecord.operation == turn_operation_name(session_id),
            )
        )
        if rec is None:
            raise AppError(404, "CONVERSATION_TURN_NOT_FOUND", "未找到对应的消息轮次记录")
        return get_conversation_turn_events_history(
            db, auth, project_id, session_id, rec.idempotency_key,
            include_task_events=include_task_events, after_id=after_id, before_id=before_id, limit=limit,
        )

    safe_limit = min(max(int(limit), 1), 500)
    stmt = select(SuperAgentEvent).where(
        SuperAgentEvent.project_id == project_id,
        SuperAgentEvent.session_id == session_id,
        SuperAgentEvent.event_family.notin_(EPHEMERAL_EVENT_TYPES),
    )
    if not include_task_events:
        stmt = stmt.where(SuperAgentEvent.task_id.is_(None))
    sub = stmt.subquery()
    earliest, latest, total_count = db.execute(select(func.min(sub.c.id), func.max(sub.c.id), func.count(sub.c.id))).one()
    if before_id is not None and int(before_id) > 0:
        rows = list(db.scalars(stmt.where(SuperAgentEvent.id < int(before_id)).order_by(SuperAgentEvent.id.desc()).limit(safe_limit + 1)).all())
        page_rows = list(reversed(rows[:safe_limit]))
    else:
        rows = list(db.scalars(stmt.where(SuperAgentEvent.id > max(int(after_id), 0)).order_by(SuperAgentEvent.id.asc()).limit(safe_limit + 1)).all())
        page_rows = rows[:safe_limit]
    history_available = int(total_count or 0) > 0
    turns, next_turn_cursor = _build_session_turn_projections(
        db, project_id=project_id, actor_user_id=auth.user_id, session_id=session_id, before_turn_id=before_turn_id,
    )
    return {
        "project_id": project_id, "session_id": session_id, "turn_id": None, "client_message_id": None,
        "history_available": history_available,
        "history_unavailable_reason": None if history_available else "no_persisted_events",
        "retention_days": EVENT_RETENTION_DAYS,
        "earliest_event_id": int(earliest) if earliest is not None else 0,
        "latest_event_id": int(latest) if latest is not None else 0,
        "has_more": len(rows) > safe_limit,
        "items": [serialize_event_envelope(ev) for ev in page_rows],
        "turns": turns, "next_turn_cursor": next_turn_cursor,
        "next_cursor": (page_rows[0] if before_id else page_rows[-1]).id if len(rows) > safe_limit else None,
    }
