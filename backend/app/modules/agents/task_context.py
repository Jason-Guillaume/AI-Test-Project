"""为协作角色装配授权研究上下文和 Token 预算感知的知识库可追溯引用片段。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.knowledge.docling_adapter import count_text_tokens
from app.modules.knowledge.schemas import KnowledgeSearchRequest
from app.modules.knowledge.service import KnowledgeService

# Agent 检索上下文装配默认 Token 预算，避免单次检索撑爆对话上下文或机械截断查询
DEFAULT_RAG_CONTEXT_TOKEN_BUDGET = 2400
MAX_AGENT_QUERY_CHARS = 2000


# 寒暄/致谢类短消息无需检索，避免无意义的 Embedding 与 Rerank 调用
_SMALL_TALK = frozenset({
    "你好", "您好", "嗨", "hi", "hello", "hey", "在吗", "在不在", "谢谢", "多谢", "感谢", "thanks", "thank you",
    "好的", "好", "ok", "收到", "明白", "再见", "拜拜", "早上好", "晚上好", "下午好",
})
def needs_knowledge_retrieval(query: str) -> bool:
    """判断本轮消息是否值得触发知识检索：空消息与寒暄致谢直接跳过。"""
    normalized = query.strip().lower().rstrip("!！。.?？~～ ")
    return bool(normalized) and normalized not in _SMALL_TALK
def allowed_knowledge_bases(
    task: SuperAgentTask, page_context: dict[str, Any] | None, agent_base_ids: list[int] | None,
) -> list[int | None]:
    """解析允许检索的知识库范围：[None] 表示项目内不限、非空 ID 列表表示受限、空列表表示拒绝全部检索。

    团队、角色白名单与本轮选择取交集；交集为空或检索被关闭时返回空列表，调用方必须据此跳过检索，
    绝不能把空范围当作“未指定”退化为检索项目内全部知识库。
    """
    context = page_context if page_context is not None else task.page_context_json or {}
    if any(ref.get("resource_type") == "knowledge_base" for ref in context.get("rejected_ids", [])):
        raise AppError(404, "KNOWLEDGE_BASE_NOT_FOUND", "所选知识库不可访问")
    if context.get("knowledge_retrieval") == "off":
        return []
    selected = list(dict.fromkeys(
        ref["id"] for ref in context.get("resolved_resources", []) if ref.get("resource_type") == "knowledge_base"
    ))
    restricted = [int(v) for v in context.get("knowledge_scope_ids") or [] if isinstance(v, int)]
    team_ids = (task.effective_team_snapshot_json or {}).get("knowledge_base_ids") or []
    if selected and any(
        (team_ids and value not in team_ids) or (agent_base_ids and value not in agent_base_ids)
        for value in selected
    ):
        raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "所选知识库超出团队或角色授权范围")
    allowlists = [ids for ids in (selected, restricted, team_ids, agent_base_ids) if ids]
    if not allowlists:
        return [None]
    scope = [value for value in allowlists[0] if all(value in ids for ids in allowlists[1:])]
    if len(scope) > 12:
        raise AppError(422, "KNOWLEDGE_SCOPE_LIMIT", "请将本次检索范围缩小至 12 个知识库")
    return list(dict.fromkeys(scope))
def _assemble_token_bounded_hits(
    raw_hits: list[dict[str, Any]], *, max_context_tokens: int
) -> list[dict[str, Any]]:
    """按来源去重与 Token 预算装配检索上下文，优先保留高分片段并保留完整引用标识。"""
    ranked = sorted(raw_hits, key=lambda h: (h["score"], h.get("rrf_score", 0.0)), reverse=True)
    assembled: list[dict[str, Any]] = []
    seen_chunks: set[int] = set()
    seen_texts: set[str] = set()
    used_tokens = 0

    for item in ranked:
        cid = int(item["chunk_id"])
        text_sig = item["content"].strip()[:240]
        if cid in seen_chunks or (text_sig and text_sig in seen_texts):
            continue
        tok = count_text_tokens(item["content"])
        if assembled and used_tokens + tok > max_context_tokens:
            continue
        seen_chunks.add(cid)
        if text_sig:
            seen_texts.add(text_sig)
        used_tokens += tok
        assembled.append(item)
    return assembled


def task_knowledge_with_diagnostics(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    query: str,
    *,
    page_context: dict[str, Any] | None = None,
    agent_base_ids: list[int] | None = None,
    max_context_tokens: int = DEFAULT_RAG_CONTEXT_TOKEN_BUDGET,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按知识库配置的检索策略执行授权检索，返回 Token 预算装配后的引用片段及诊断元数据。"""
    clean_query = " ".join(query.strip().split())[:MAX_AGENT_QUERY_CHARS]
    if not needs_knowledge_retrieval(clean_query):
        return [], {"retrieval_mode": "skipped", "hit_count": 0, "skip_reason": "no_retrieval_intent"}
    scope = allowed_knowledge_bases(task, page_context, agent_base_ids)
    if not scope:
        return [], {"retrieval_mode": "denied", "hit_count": 0, "skip_reason": "empty_knowledge_scope", "knowledge_base_ids": []}
    kb_ids = [b for b in scope if isinstance(b, int)]
    req = KnowledgeSearchRequest(
        query=clean_query,
        knowledge_base_id=kb_ids[0] if len(kb_ids) == 1 else None,
        knowledge_base_ids=kb_ids if len(kb_ids) > 1 else None,
    )
    response = KnowledgeService.agent_search(db, auth, task.project_id, req)

    raw_hits: list[dict[str, Any]] = []
    for hit in response.hits:
        raw_hits.append(
            {
                "document_id": hit.document_id,
                "document_version": hit.document_version,
                "chunk_id": hit.chunk_id,
                "knowledge_base_id": hit.knowledge_base_id,
                "title": hit.title,
                "section_path": hit.section_path,
                "page_number": hit.page_number,
                "score": hit.score,
                "rrf_score": hit.rrf_score,
                "rerank_score": hit.rerank_score,
                "content": hit.content,
                "citation_label": hit.citation.citation_label if hit.citation else f"doc#{hit.document_id}",
                "untrusted_data": True,
                "trust_level": "UNTRUSTED_KNOWLEDGE",
            }
        )
    assembled = _assemble_token_bounded_hits(raw_hits, max_context_tokens=max_context_tokens)
    diag = {
        "retrieval_mode": response.retrieval_mode,
        "embedding_model": response.embedding_model,
        "rerank_model": response.rerank_model,
        "vector_available": response.vector_available,
        "vector_status": response.diagnostics.vector_status,
        "rerank_status": response.diagnostics.rerank_status,
        "degraded_reason": response.degraded_reason,
        "stage_timings_ms": response.diagnostics.stage_timings_ms.model_dump(),
        "vector_coverage_ratio": response.diagnostics.vector_coverage_ratio,
        "raw_hit_count": len(raw_hits),
        "assembled_hit_count": len(assembled),
        "knowledge_base_ids": kb_ids,
    }
    return assembled, diag


def task_knowledge(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    query: str,
    *,
    page_context: dict[str, Any] | None = None,
    agent_base_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """Supervisor / Planner / Worker 共享的授权知识检索入口（遵循 KB 配置与 Token 预算）。"""
    hits, _ = task_knowledge_with_diagnostics(
        db, auth, task, query, page_context=page_context, agent_base_ids=agent_base_ids
    )
    return hits
