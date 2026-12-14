"""为协作角色装配授权研究上下文和 Token 预算感知的知识库可追溯引用片段。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.knowledge.docling_adapter import count_text_tokens
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.schemas import KnowledgeSearchRequest
from app.modules.knowledge.service import KnowledgeService

SummaryTrustPolicy = Literal["approved_only", "verified_or_approved"]
_VALID_TRUST_POLICIES = frozenset({"approved_only", "verified_or_approved"})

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


def _is_rag_degraded(diag: dict[str, Any]) -> bool:
    """判定本次 RAG 检索是否发生降级（如向量不可用回退词法、Embedding/Rerank 异常等）。"""
    if diag.get("degraded_reason"):
        return True
    vec_status = str(diag.get("vector_status") or "").lower()
    rerank_status = str(diag.get("rerank_status") or "").lower()
    if vec_status in {"degraded", "failed", "unavailable", "error"}:
        return True
    if rerank_status in {"degraded", "failed", "error"}:
        return True
    return False


def _extract_policy_pair(container: Any) -> tuple[bool | None, str | None]:
    """从策略字典或其 knowledge_retrieval_policy 子块提取可选摘要路由开关与信任策略。"""
    if not isinstance(container, dict):
        return None, None
    nested = container.get("knowledge_retrieval_policy")
    src = nested if isinstance(nested, dict) else container
    use_val = src.get("use_summary_routing")
    if use_val is None and "summary_routing_enabled" in src:
        use_val = src.get("summary_routing_enabled")
    use_flag = bool(use_val) if isinstance(use_val, bool) else None
    trust_raw = src.get("summary_trust_policy")
    trust_val = str(trust_raw) if trust_raw in _VALID_TRUST_POLICIES else None
    return use_flag, trust_val


def resolve_summary_routing_policy(
    db: Session,
    *,
    project_id: int,
    kb_ids: list[int],
    page_context: dict[str, Any] | None = None,
    team_snapshot: dict[str, Any] | None = None,
    agent_policy: dict[str, Any] | None = None,
    explicit_use: bool | None = None,
    explicit_trust_policy: str | None = None,
) -> tuple[bool, SummaryTrustPolicy]:
    """按优先级解析摘要辅助路由开关与信任策略（默认关闭，绝不隐式开启）。"""
    resolved_use: bool | None = explicit_use if isinstance(explicit_use, bool) else None
    resolved_trust: str | None = explicit_trust_policy if explicit_trust_policy in _VALID_TRUST_POLICIES else None

    for candidate in (
        page_context,
        agent_policy,
        (team_snapshot or {}).get("role_model_policies_json"),
        team_snapshot,
    ):
        u_val, t_val = _extract_policy_pair(candidate)
        if resolved_use is None and u_val is not None:
            resolved_use = u_val
        if resolved_trust is None and t_val is not None:
            resolved_trust = t_val

    if resolved_use is None or resolved_trust is None:
        stmt = select(KnowledgeBase.retrieval_config_json).where(
            KnowledgeBase.project_id == project_id,
            KnowledgeBase.deleted_at.is_(None),
        )
        if kb_ids:
            stmt = stmt.where(KnowledgeBase.id.in_(kb_ids))
        for cfg_json in db.scalars(stmt).all():
            u_val, t_val = _extract_policy_pair(cfg_json)
            if resolved_use is None and u_val is True:
                resolved_use = True
            if resolved_trust is None and t_val is not None:
                resolved_trust = t_val

    final_trust: SummaryTrustPolicy = (
        "verified_or_approved" if resolved_trust == "verified_or_approved" else "approved_only"
    )
    return bool(resolved_use) if resolved_use is not None else False, final_trust


def build_bounded_summary_routing_trace(trace: Any) -> dict[str, Any]:
    """将 SummaryRoutingTraceOut 裁剪为有界可观测轨迹（零原文正文、零敏感凭据）。"""
    if trace is None or not getattr(trace, "enabled", False):
        return {"enabled": False, "status": "disabled"}
    hints = list(getattr(trace, "matched_hints", None) or [])
    fallback_used = bool(getattr(trace, "fallback_used", False))
    return {
        "enabled": True,
        "status": "fallback_raw" if fallback_used else "used",
        "trust_policy": str(getattr(trace, "trust_policy", "approved_only")),
        "eligible_summary_count": int(getattr(trace, "eligible_summary_count", 0)),
        "matched_hint_count": len(hints),
        "matched_summary_refs": [
            {
                "summary_id": int(h.summary_id),
                "revision_number": int(h.revision_number),
                "scope_type": str(h.scope_type),
                "review_status": str(h.review_status),
                "verification_status": str(h.verification_status),
            }
            for h in hints[:8]
        ],
        "candidate_doc_count": len(getattr(trace, "candidate_doc_ids", None) or []),
        "boosted_hit_count": int(getattr(trace, "boosted_hit_count", 0)),
        "fallback_used": fallback_used,
        "routing_ms": float(getattr(trace, "routing_ms", 0.0)),
    }


def emit_rag_diagnostics_events(
    on_event: Callable[[str, dict[str, Any]], None] | None,
    diag: dict[str, Any],
) -> None:
    """将 RAG 检索诊断结果发射为标准事件（rag.retrieval.completed 及必要时的 rag.retrieval.degraded）。"""
    if on_event is None:
        return
    mode = str(diag.get("retrieval_mode") or "")
    if mode in {"skipped", "denied"}:
        return
    on_event(
        "rag.retrieval.completed",
        {
            "retrieval_mode": mode,
            "embedding_model": str(diag.get("embedding_model") or ""),
            "rerank_model": str(diag.get("rerank_model") or ""),
            "vector_available": bool(diag.get("vector_available")),
            "raw_hit_count": int(diag.get("raw_hit_count") or 0),
            "assembled_hit_count": int(diag.get("assembled_hit_count") or 0),
            "stage_timings_ms": dict(diag.get("stage_timings_ms") or {}),
            "knowledge_base_ids": list(diag.get("knowledge_base_ids") or []),
            "vector_coverage_ratio": diag.get("vector_coverage_ratio"),
            "summary_routing": diag.get("summary_routing_trace") or {"enabled": False, "status": "disabled"},
        },
    )
    if diag.get("is_degraded") or _is_rag_degraded(diag):
        on_event(
            "rag.retrieval.degraded",
            {
                "retrieval_mode": mode,
                "degraded_reason": str(diag.get("degraded_reason") or "vector_or_rerank_degraded"),
                "vector_status": str(diag.get("vector_status") or ""),
                "rerank_status": str(diag.get("rerank_status") or ""),
                "knowledge_base_ids": list(diag.get("knowledge_base_ids") or []),
            },
        )


def _format_raw_hits(response: Any) -> list[dict[str, Any]]:
    return [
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
        for hit in response.hits
    ]


def task_knowledge_with_diagnostics(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    query: str,
    *,
    page_context: dict[str, Any] | None = None,
    agent_base_ids: list[int] | None = None,
    agent_policy: dict[str, Any] | None = None,
    use_summary_routing: bool | None = None,
    summary_trust_policy: str | None = None,
    max_context_tokens: int = DEFAULT_RAG_CONTEXT_TOKEN_BUDGET,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按知识库配置的检索策略执行授权检索，返回 Token 预算装配后的引用片段及诊断元数据。"""
    clean_query = " ".join(query.strip().split())[:MAX_AGENT_QUERY_CHARS]
    if not needs_knowledge_retrieval(clean_query):
        return [], {
            "retrieval_mode": "skipped", "hit_count": 0, "raw_hit_count": 0,
            "assembled_hit_count": 0, "skip_reason": "no_retrieval_intent", "is_degraded": False,
        }
    scope = allowed_knowledge_bases(task, page_context, agent_base_ids)
    if not scope:
        return [], {
            "retrieval_mode": "denied", "hit_count": 0, "raw_hit_count": 0,
            "assembled_hit_count": 0, "skip_reason": "empty_knowledge_scope",
            "knowledge_base_ids": [], "is_degraded": False,
        }
    kb_ids = [b for b in scope if isinstance(b, int)]
    eff_use_routing, eff_trust_policy = resolve_summary_routing_policy(
        db,
        project_id=task.project_id,
        kb_ids=kb_ids,
        page_context=page_context if page_context is not None else task.page_context_json,
        team_snapshot=task.effective_team_snapshot_json,
        agent_policy=agent_policy,
        explicit_use=use_summary_routing,
        explicit_trust_policy=summary_trust_policy,
    )
    query_preview = redact_sensitive_text(clean_query)[:120]
    if on_event is not None:
        on_event(
            "rag.retrieval.started",
            {"query_preview": query_preview, "knowledge_base_ids": kb_ids, "use_summary_routing": eff_use_routing},
        )

    req = KnowledgeSearchRequest(
        query=clean_query,
        knowledge_base_id=kb_ids[0] if len(kb_ids) == 1 else None,
        knowledge_base_ids=kb_ids if len(kb_ids) > 1 else None,
        use_summary_routing=eff_use_routing,
        summary_trust_policy=eff_trust_policy,
    )
    response = KnowledgeService.agent_search(db, auth, task.project_id, req)
    raw_hits = _format_raw_hits(response)
    assembled = _assemble_token_bounded_hits(raw_hits, max_context_tokens=max_context_tokens)
    routing_trace = build_bounded_summary_routing_trace(getattr(response, "summary_routing_trace", None))
    diag: dict[str, Any] = {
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
        "summary_routing_trace": routing_trace,
    }
    diag["is_degraded"] = _is_rag_degraded(diag)
    emit_rag_diagnostics_events(on_event, diag)
    return assembled, diag


def task_knowledge(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    query: str,
    *,
    page_context: dict[str, Any] | None = None,
    agent_base_ids: list[int] | None = None,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Supervisor / Planner / Worker 共享的授权知识检索入口（遵循 KB 配置与 Token 预算）。"""
    hits, _ = task_knowledge_with_diagnostics(
        db, auth, task, query, page_context=page_context, agent_base_ids=agent_base_ids, on_event=on_event
    )
    return hits
