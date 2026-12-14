"""知识中心关联业务资产与 SuperAgent 安全交接 REST API 路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.knowledge.integrations.handoff import preview_agent_handoff
from app.modules.knowledge.integrations.related_assets import list_document_related_assets
from app.modules.knowledge.integrations.schemas import (
    AgentHandoffPreviewRequest,
    AgentHandoffPreviewResponse,
    RelatedAssetsResponse,
)

router = APIRouter(tags=["knowledge-integrations"])


@router.get(
    "/projects/{project_id}/knowledge/documents/{document_id}/related-assets",
    response_model=RelatedAssetsResponse,
)
def get_document_related_assets(
    project_id: int,
    document_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> RelatedAssetsResponse:
    """获取文档经核验的真实业务资产同步关联列表。"""
    return list_document_related_assets(db, auth, project_id, document_id)


@router.post(
    "/projects/{project_id}/knowledge/handoff/preview",
    response_model=AgentHandoffPreviewResponse,
)
def post_agent_handoff_preview(
    project_id: int,
    body: AgentHandoffPreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentHandoffPreviewResponse:
    """生成知识交接给 SuperAgent 的有界 Scope Manifest 与预填提示词预览（不触发 LLM 调用）。"""
    return preview_agent_handoff(db, auth, project_id, body)
