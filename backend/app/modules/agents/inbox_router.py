"""人工介入待处理事项分页路由：SuperAgent Inbox 与未关联会话工具审批各自返回服务端总数。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.agents.inbox_service import list_inbox_page, list_unlinked_approvals_page
from app.modules.agents.session_schemas import ApprovalOut
from app.modules.agents.workspace_schemas import HumanRequestOut

inbox_router = APIRouter()


class HumanRequestPageOut(BaseModel):
    items: list[HumanRequestOut]
    total: int
    page: int
    page_size: int
    pending_total: int


class ApprovalPageOut(BaseModel):
    items: list[ApprovalOut]
    total: int
    page: int
    page_size: int
    pending_total: int


@inbox_router.get("/projects/{project_id}/superagent/inbox/paged", response_model=HumanRequestPageOut)
def list_inbox_paged(
    project_id: int,
    status_filter: str | None = Query(default=None, alias="status", max_length=24),
    request_type: str | None = Query(default=None, max_length=32),
    keyword: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return list_inbox_page(
        db, auth, project_id, status=status_filter, request_type=request_type,
        keyword=keyword, page=page, page_size=page_size,
    )


@inbox_router.get("/projects/{project_id}/agent-approvals/paged", response_model=ApprovalPageOut)
def list_unlinked_approvals_paged(
    project_id: int,
    status_filter: str | None = Query(default=None, alias="status", max_length=24),
    keyword: str = Query(default="", max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return list_unlinked_approvals_page(
        db, auth, project_id, status=status_filter, keyword=keyword, page=page, page_size=page_size,
    )
