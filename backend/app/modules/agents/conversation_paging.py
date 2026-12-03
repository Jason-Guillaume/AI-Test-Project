"""SuperAgent 会话 CRUD、最新页默认加载与稳定游标分页服务模块。

设计不变量：
- 默认返回最新一页（默认 50 条，上限 100 条），并按时间正序（id 升序）返回给前端渲染；
- 仅使用基于稳定自增消息 ID 的校验型游标（`before`），杜绝 offset 分页在并发插入时发生漏条或重复；
- 展示分页与模型推理上下文窗口严格分离，不向大模型透传全量前端历史。
"""
from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.models import AgentMessage, AgentSession, ModelConfig
from app.modules.agents.team_service import TeamGovernanceService
from app.modules.agents.workspace_models import (
    SuperAgentHumanRequest,
    SuperAgentTask,
    SuperAgentWorkerRun,
)

DEFAULT_MESSAGE_PAGE_SIZE = 50
MAX_MESSAGE_PAGE_SIZE = 100


def encode_message_cursor(message_id: int) -> str:
    """将稳定消息 ID 编码为不透明 URL 安全游标。"""
    raw = json.dumps({"v": 1, "id": int(message_id)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_message_cursor(cursor: str | None) -> int | None:
    """解析并校验 `before` 游标；支持不透明游标与正整数 ID，非法值返回 422。"""
    if cursor is None:
        return None
    cleaned = cursor.strip()
    if not cleaned:
        return None
    if cleaned.isdigit():
        val = int(cleaned)
        if val <= 0:
            raise AppError(422, "INVALID_CURSOR", "消息分页游标必须为正整数")
        return val
    try:
        padded = cleaned + "=" * (-len(cleaned) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ValueError("cursor version invalid")
        msg_id = int(payload["id"])
        if msg_id <= 0:
            raise ValueError("cursor id non-positive")
        return msg_id
    except Exception as exc:  # noqa: BLE001
        raise AppError(422, "INVALID_CURSOR", "消息分页游标格式无效") from exc


def serialize_conversation_message(msg: AgentMessage) -> dict[str, Any]:
    """序列化单条持久会话消息。"""
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "structured_output": msg.structured_output,
        "job_id": msg.job_id,
        "trace_id": msg.trace_id,
        "token_count": msg.token_count,
        "usage_source": msg.usage_source,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
    }


def fetch_conversation_messages_page(
    db: Session,
    session_id: int,
    *,
    before: str | None = None,
    limit: int = DEFAULT_MESSAGE_PAGE_SIZE,
) -> dict[str, Any]:
    """按最新页优先与 `before` 游标拉取一页消息，返回按 id 升序排列的展示列表。"""
    page_size = min(max(int(limit), 1), MAX_MESSAGE_PAGE_SIZE)
    before_id = decode_message_cursor(before)
    stmt = select(AgentMessage).where(AgentMessage.session_id == session_id)
    if before_id is not None:
        stmt = stmt.where(AgentMessage.id < before_id)
    rows = list(db.scalars(stmt.order_by(AgentMessage.id.desc()).limit(page_size + 1)).all())
    has_more = len(rows) > page_size
    page_rows = list(reversed(rows[:page_size]))
    next_cursor = encode_message_cursor(page_rows[0].id) if has_more and page_rows else None
    return {
        "messages": [serialize_conversation_message(m) for m in page_rows],
        "has_more": has_more,
        "next_before_cursor": next_cursor,
        "page_size": page_size,
    }


def serialize_conversation(db: Session, sess: AgentSession) -> dict[str, Any]:
    active_task = (
        db.scalar(select(SuperAgentTask).where(SuperAgentTask.id == sess.active_task_id, SuperAgentTask.project_id == sess.project_id))
        if sess.active_task_id else None
    )
    running_workers = pending_reqs = 0
    if active_task is not None:
        running_workers = int(db.scalar(
            select(func.count()).select_from(SuperAgentWorkerRun).where(
                SuperAgentWorkerRun.task_id == active_task.id,
                SuperAgentWorkerRun.plan_version == active_task.current_plan_version,
                SuperAgentWorkerRun.phase.in_(["running", "ready", "review_pending"]),
            )
        ) or 0)
        pending_reqs = int(db.scalar(
            select(func.count()).select_from(SuperAgentHumanRequest).where(
                SuperAgentHumanRequest.task_id == active_task.id, SuperAgentHumanRequest.status == "pending",
            )
        ) or 0)
    last_ts = sess.last_activity_at or sess.updated_at
    return {
        "id": sess.id, "project_id": sess.project_id, "user_id": sess.user_id,
        "title": sess.title, "status": sess.status,
        "active_task_id": sess.active_task_id,
        "active_task_phase": active_task.phase if active_task else None,
        "active_task_status": active_task.status if active_task else None,
        "active_task_mode": active_task.mode if active_task else None,
        "running_worker_count": running_workers, "pending_human_requests_count": pending_reqs,
        "page_context_json": sess.page_context_json or {}, "pinned_context_json": sess.pinned_context_json or {},
        "last_message_preview": sess.last_message_preview or "",
        "last_activity_at": last_ts.isoformat() if last_ts else None, "revision": sess.revision,
        "clarification_pending": bool(((sess.task_state_json or {}).get("clarification") or {}).get("pending")),
        "created_at": sess.created_at.isoformat() if sess.created_at else None,
        "updated_at": sess.updated_at.isoformat() if sess.updated_at else None,
    }


def list_conversations(
    db: Session, auth: AuthContext, project_id: int, *, q: str = "", include_archived: bool = False, limit: int = 50
) -> list[dict[str, Any]]:
    resolve_project_context(db, auth, project_id, min_role="viewer")
    stmt = select(AgentSession).where(AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id)
    if not include_archived:
        stmt = stmt.where(AgentSession.status != "archived")
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(AgentSession.title.ilike(like) | AgentSession.last_message_preview.ilike(like))
    rows = list(db.scalars(stmt.order_by(AgentSession.updated_at.desc(), AgentSession.id.desc()).limit(min(max(limit, 1), 100))).all())
    return [serialize_conversation(db, row) for row in rows]


def create_conversation(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    title: str | None = None,
    page_context: dict[str, Any] | None = None,
    pinned_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolve_project_context(db, auth, project_id, min_role="viewer")
    team = TeamGovernanceService.ensure_default_team(db, auth, project_id)
    resolved_ctx = resolve_page_context(db, auth, project_id, page_context) if page_context else {}
    sess = AgentSession(
        project_id=project_id,
        user_id=auth.user_id,
        agent_id=team.supervisor_agent_id,
        title=redact_sensitive_text((title or "新对话").strip())[:200] or "新对话",
        status="active",
        page_context_json=resolved_ctx,
        pinned_context_json=pinned_context if pinned_context is not None else resolved_ctx,
        last_activity_at=datetime.now(UTC),
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return serialize_conversation(db, sess)


def get_conversation_detail(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    *,
    before: str | None = None,
    limit: int = DEFAULT_MESSAGE_PAGE_SIZE,
) -> dict[str, Any]:
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    page = fetch_conversation_messages_page(db, sess.id, before=before, limit=limit)
    linked_tasks = list(
        db.scalars(select(SuperAgentTask).where(SuperAgentTask.session_id == sess.id, SuperAgentTask.project_id == project_id).order_by(SuperAgentTask.id.desc()).limit(20)).all()
    )
    active_models = int(
        db.scalar(
            select(func.count())
            .select_from(ModelConfig)
            .where(ModelConfig.model_kind == "chat", ModelConfig.is_active.is_(True))
        )
        or 0
    )
    return {
        "conversation": serialize_conversation(db, sess),
        "messages": page["messages"],
        "has_more": page["has_more"],
        "next_before_cursor": page["next_before_cursor"],
        "page_size": page["page_size"],
        "tasks": [
            {"id": t.id, "title": t.title, "mode": t.mode, "phase": t.phase, "status": t.status, "current_plan_version": t.current_plan_version}
            for t in linked_tasks
        ],
        "has_active_chat_model": active_models > 0,
    }


def list_conversation_messages(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    *,
    before: str | None = None,
    limit: int = DEFAULT_MESSAGE_PAGE_SIZE,
) -> dict[str, Any]:
    """按游标分页读取指定会话的历史消息页，强制校验项目与用户归属。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    return fetch_conversation_messages_page(db, sess.id, before=before, limit=limit)


def update_conversation(
    db: Session,
    auth: AuthContext,
    project_id: int,
    session_id: int,
    *,
    title: str | None = None,
    status: str | None = None,
    pinned_context: dict[str, Any] | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    resolve_project_context(db, auth, project_id, min_role="viewer")
    sess = db.scalar(
        select(AgentSession)
        .where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id)
        .with_for_update()
    )
    if sess is None:
        raise AppError(404, "CONVERSATION_NOT_FOUND", "对话不存在或不属于当前项目")
    if expected_revision is not None and sess.revision != expected_revision:
        raise AppError(409, "CONVERSATION_REVISION_CONFLICT", "对话状态已更新，请刷新后重试")
    if title is not None:
        cleaned = redact_sensitive_text(title.strip())[:200]
        if not cleaned:
            raise AppError(422, "TITLE_REQUIRED", "对话标题不能为空")
        sess.title = cleaned
    if status in {"active", "archived"}:
        sess.status = status
    if pinned_context is not None:
        sess.pinned_context_json = resolve_page_context(db, auth, project_id, pinned_context) if pinned_context else {}
    sess.revision += 1
    db.commit()
    db.refresh(sess)
    return serialize_conversation(db, sess)
