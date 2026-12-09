"""人工介入待处理事项的服务端分页查询服务。

- SuperAgent Inbox 与未关联 Inbox 的会话工具审批分别分页，均返回服务端总数与待处理总数；
- 状态、类型与关键词筛选在数据库完成，避免在截断数据上做前端过滤。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.agents.models import AgentApproval
from app.modules.agents.workspace_models import SuperAgentHumanRequest

# 前端「已通过」筛选对会话工具审批包含已执行状态
_APPROVED_APPROVAL_STATUSES = ("approved", "executed")


def _like(keyword: str) -> str:
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _page(db: Session, stmt: Select[Any], order_col: Any, page: int, page_size: int) -> tuple[list[Any], int]:
    total = int(db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)
    rows = db.scalars(stmt.order_by(order_col.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return list(rows), total


def list_inbox_page(
    db: Session, auth: AuthContext, project_id: int, *,
    status: str | None, request_type: str | None, keyword: str, page: int, page_size: int,
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="viewer")
    model = SuperAgentHumanRequest
    stmt = select(model).where(model.project_id == project_id)
    if status:
        stmt = stmt.where(model.status == status)
    if request_type:
        stmt = stmt.where(model.request_type == request_type)
    if keyword.strip():
        pattern = _like(keyword.strip())
        columns = (model.title, model.prompt, model.requested_by_worker, model.impact_summary)
        stmt = stmt.where(or_(*(col.ilike(pattern, escape="\\") for col in columns)))
    rows, total = _page(db, stmt, model.id, page, page_size)
    pending_total = int(db.scalar(
        select(func.count()).select_from(model).where(model.project_id == project_id, model.status == "pending")
    ) or 0)
    return {"items": rows, "total": total, "page": page, "page_size": page_size, "pending_total": pending_total}


def list_unlinked_approvals_page(
    db: Session, auth: AuthContext, project_id: int, *,
    status: str | None, keyword: str, page: int, page_size: int,
) -> dict[str, Any]:
    """分页查询未被 SuperAgent Inbox 关联的会话工具审批（已关联的审批在 Inbox 中处理，避免重复展示）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    # 沿用原列表语义：查询时把已过期的待审批标记为 expired，保证待处理计数准确
    db.execute(
        update(AgentApproval)
        .where(
            AgentApproval.project_id == project_id,
            AgentApproval.status == "pending",
            AgentApproval.expires_at <= datetime.now(UTC),
        )
        .values(status="expired")
    )
    db.commit()
    linked = select(SuperAgentHumanRequest.approval_id).where(
        SuperAgentHumanRequest.project_id == project_id, SuperAgentHumanRequest.approval_id.is_not(None),
    )
    base = select(AgentApproval).where(AgentApproval.project_id == project_id, AgentApproval.id.not_in(linked))
    stmt = base
    if status == "approved":
        stmt = stmt.where(AgentApproval.status.in_(_APPROVED_APPROVAL_STATUSES))
    elif status:
        stmt = stmt.where(AgentApproval.status == status)
    if keyword.strip():
        pattern = _like(keyword.strip())
        stmt = stmt.where(or_(
            AgentApproval.tool_name.ilike(pattern, escape="\\"),
            AgentApproval.operation_summary.ilike(pattern, escape="\\"),
        ))
    rows, total = _page(db, stmt, AgentApproval.id, page, page_size)
    pending_total = int(db.scalar(
        select(func.count()).select_from(base.where(AgentApproval.status == "pending").subquery())
    ) or 0)
    return {"items": rows, "total": total, "page": page, "page_size": page_size, "pending_total": pending_total}
