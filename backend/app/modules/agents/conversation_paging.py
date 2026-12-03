"""SuperAgent 会话消息最新页默认加载与稳定游标分页辅助模块。

设计不变量：
- 默认返回最新一页（默认 50 条，上限 100 条），并按时间正序（id 升序）返回给前端渲染；
- 仅使用基于稳定自增消息 ID 的校验型游标（`before`），杜绝 offset 分页在并发插入时发生漏条或重复；
- 展示分页与模型推理上下文窗口严格分离，不向大模型透传全量前端历史。
"""
from __future__ import annotations

import base64
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.agents.models import AgentMessage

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
