"""为协作角色装配授权研究上下文和可追溯的知识库片段。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.knowledge.schemas import KnowledgeSearchRequest
from app.modules.knowledge.service import KnowledgeService


def allowed_knowledge_bases(
    task: SuperAgentTask, page_context: dict[str, Any] | None, agent_base_ids: list[int] | None,
) -> list[int | None]:
    context = page_context if page_context is not None else task.page_context_json or {}
    if any(ref.get("resource_type") == "knowledge_base" for ref in context.get("rejected_ids", [])):
        raise AppError(404, "KNOWLEDGE_BASE_NOT_FOUND", "所选知识库不可访问")
    selected = list(dict.fromkeys(
        ref["id"] for ref in context.get("resolved_resources", []) if ref.get("resource_type") == "knowledge_base"
    ))
    team_ids = (task.effective_team_snapshot_json or {}).get("knowledge_base_ids") or []
    scope = selected or team_ids or agent_base_ids or [None]
    if selected and any(
        (team_ids and value not in team_ids) or (agent_base_ids and value not in agent_base_ids)
        for value in selected
    ):
        raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "所选知识库超出团队或角色授权范围")
    scope = [
        value for value in scope
        if (not team_ids or value in team_ids) and (not agent_base_ids or value in agent_base_ids)
    ]
    if len(scope) > 12:
        raise AppError(422, "KNOWLEDGE_SCOPE_LIMIT", "请将本次检索范围缩小至 12 个知识库")
    return scope


def task_knowledge(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    query: str,
    *,
    page_context: dict[str, Any] | None = None,
    agent_base_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    scope = allowed_knowledge_bases(task, page_context, agent_base_ids)
    hits: dict[int, dict[str, Any]] = {}
    for base_id in scope:
        response = KnowledgeService.agent_search(
            db, auth, task.project_id, KnowledgeSearchRequest(query=query[:300], top_k=5, knowledge_base_id=base_id)
        )
        for hit in response.hits:
            hits[hit.chunk_id] = {
                "document_id": hit.document_id, "chunk_id": hit.chunk_id, "title": hit.title,
                "score": hit.score, "content": hit.content, "untrusted_data": True,
            }
    return sorted(hits.values(), key=lambda hit: hit["score"], reverse=True)[:8]
