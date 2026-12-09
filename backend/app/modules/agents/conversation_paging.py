"""SuperAgent 会话 CRUD、最新页默认加载与稳定游标分页服务模块。

设计不变量：
- 默认返回最新一页（默认 50 条，上限 100 条），并按时间正序（id 升序）返回给前端渲染；
- 仅使用基于稳定自增消息 ID 的校验型游标（`before`），杜绝 offset 分页在并发插入时发生漏条或重复；
- 展示分页与模型推理上下文窗口严格分离，不向大模型透传全量前端历史。
"""
from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.models import AgentConfig, AgentMessage, AgentSession, AgentSkill, ModelConfig
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.workspace_models import (
    AgentTeam,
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
    stmt = _build_conversations_query(project_id, auth.user_id, keyword=q, include_archived=include_archived)
    rows = list(db.scalars(stmt.order_by(AgentSession.updated_at.desc(), AgentSession.id.desc()).limit(min(max(limit, 1), 100))).all())
    return [serialize_conversation(db, row) for row in rows]


def _build_conversations_query(
    project_id: int, user_id: int, *, keyword: str = "", include_archived: bool = False
) -> Any:
    stmt = select(AgentSession).where(AgentSession.project_id == project_id, AgentSession.user_id == user_id)
    if not include_archived:
        stmt = stmt.where(AgentSession.status != "archived")
    cleaned = keyword.strip()
    if cleaned:
        like = f"%{cleaned}%"
        stmt = stmt.where(AgentSession.title.ilike(like) | AgentSession.last_message_preview.ilike(like))
    return stmt


def list_conversations_paged(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: str = "",
    include_archived: bool = False,
) -> dict[str, Any]:
    """服务端分页查询项目内当前用户的历史对话，返回稳定排序与真实总数。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    safe_page = max(int(page), 1)
    safe_size = min(max(int(page_size), 1), 100)
    base_stmt = _build_conversations_query(
        project_id, auth.user_id, keyword=keyword, include_archived=include_archived
    )
    total = int(db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0)
    rows = list(
        db.scalars(
            base_stmt.order_by(AgentSession.updated_at.desc(), AgentSession.id.desc())
            .offset((safe_page - 1) * safe_size)
            .limit(safe_size)
        ).all()
    )
    return {
        "items": [serialize_conversation(db, row) for row in rows],
        "total": total,
        "page": safe_page,
        "page_size": safe_size,
    }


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


def resolve_supervisor_readonly_toolsets(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    agent_cfg: Any | None = None,
    team_snapshot: dict[str, Any] | None = None,
    allowed_tools: list[str] | None = None,
) -> list[Any]:
    """按完整解析链路（Agent/Team allowlist ∩ 用户权限 ∩ 项目范围 ∩ 本地策略）挂载 Supervisor 只读工具集。"""
    from app.modules.agents.supervisor_tools import build_supervisor_readonly_toolset

    resolved_agent = agent_cfg
    resolved_snap = team_snapshot
    if resolved_agent is None and resolved_snap is None:
        team = db.scalar(
            select(AgentTeam)
            .where(AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None), AgentTeam.enabled.is_(True))
            .order_by(AgentTeam.is_default.desc(), AgentTeam.id.asc())
        )
        if team is None or team.supervisor_agent_id is None:
            return []
        resolved_snap = snapshot_team_config(db, project_id, team)
        resolved_agent = db.scalar(
            select(AgentConfig).where(
                AgentConfig.id == team.supervisor_agent_id,
                AgentConfig.project_id == project_id,
                AgentConfig.deleted_at.is_(None),
                AgentConfig.enabled.is_(True),
            )
        )
        if resolved_agent is None:
            return []
    toolset = build_supervisor_readonly_toolset(
        db, project_id, auth, on_event=on_event,
        agent_cfg=resolved_agent, team_snapshot=resolved_snap,
        allowed_tools=allowed_tools, missing_config_policy="deny_all",
    )
    return [toolset] if toolset.tools else []


def emit_session_skill_diagnostics(
    db: Session, *, project_id: int, effective_role: str, sess: AgentSession, agent_cfg: Any, stream: Any
) -> None:
    """向实时事件下沉通道发射会话可用 Skill 索引与已钉选加载的 Skill 预算诊断。"""
    if stream is None:
        return
    index = SkillManagerService.list_skill_index(
        db, project_id, user_role=effective_role, agent_slug=agent_cfg.slug, allowed_skills=list(agent_cfg.allowed_skills or [])
    )
    stream.emit("skill.index.loaded", {"available_count": len(index), "slugs": [str(it.get("slug", "")) for it in index[:50]]})
    pinned = list(sess.loaded_skills or [])
    if not pinned:
        return
    budget_left = max(0, int(agent_cfg.token_budget))
    rows = db.scalars(
        select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.slug.in_(pinned), AgentSkill.enabled.is_(True))
    ).all()
    for sk in rows:
        cost = estimate_tokens_marked(sk.markdown_content or "")
        budget_left = max(0, budget_left - cost)
        res = sk.resources_json if isinstance(sk.resources_json, dict) else {}
        files = res.get("files") if isinstance(res.get("files"), list) else []
        stream.emit(
            "skill.loaded",
            {"slug": sk.slug, "version": sk.version, "token_cost": cost, "budget_remaining": budget_left, "source": "pinned", "resources_count": len(files)},
        )
