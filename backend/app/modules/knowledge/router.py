"""知识库 REST API 路由。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.knowledge.service import KnowledgeService

router = APIRouter(tags=["knowledge"])


class KnowledgeDocCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1)
    source_type: str = "markdown"
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeDocOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    title: str
    source_type: str
    chunk_count: int
    created_at: datetime


@router.get("/projects/{project_id}/knowledge/documents", response_model=list[KnowledgeDocOut])
def list_documents(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[KnowledgeDocOut]:
    return [KnowledgeDocOut.model_validate(d) for d in KnowledgeService.list_documents(db, auth, project_id)]


@router.post("/projects/{project_id}/knowledge/documents", response_model=KnowledgeDocOut, status_code=status.HTTP_201_CREATED)
def create_document(project_id: int, body: KnowledgeDocCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> KnowledgeDocOut:
    return KnowledgeDocOut.model_validate(
        KnowledgeService.create_document(db, auth, project_id, title=body.title, content=body.content, source_type=body.source_type, metadata=body.metadata)
    )


@router.get("/projects/{project_id}/knowledge/search")
def search_knowledge(
    project_id: int,
    q: str = Query(..., min_length=1),
    top_k: int = Query(5, ge=1, le=20),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return KnowledgeService.search(db, auth, project_id, query=q, top_k=top_k)
