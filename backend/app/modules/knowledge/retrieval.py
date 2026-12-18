"""语义向量 + 中文关键词混合检索引擎（多库异构指纹分组、官方 RRF、重排治理与全阶段诊断）。"""
from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.observability import TraceRecorder
from app.modules.knowledge.models import KnowledgeBase, KnowledgeSection
from app.modules.knowledge.retrieval_fusion import (
    apply_rerank,
    assemble_search_hits,
    fuse_rrf_candidates,
)
from app.modules.knowledge.retrieval_recall import (
    HNSW_INDEXED_DIMS,
    build_common_filters,
    compute_vector_coverage,
    keyword_recall_sql,
    resolve_target_kbs,
)
from app.modules.knowledge.retrieval_routing import (
    apply_summary_routing_boost,
    compute_summary_routing_hints,
)
from app.modules.knowledge.retrieval_vector import run_grouped_vector_recall
from app.modules.knowledge.schemas import (
    AgentKnowledgeSearchResponse,
    KnowledgeSearchRequest,
    RetrievalConfig,
    RetrievalDiagnosticsOut,
    StageTimingsOut,
)
from app.modules.knowledge.schemas_search import SummaryRoutingTraceOut

logger = logging.getLogger(__name__)

__all__ = ["HNSW_INDEXED_DIMS", "hybrid_search"]


def _resolve_effective_config(primary_kb: KnowledgeBase | None, req: KnowledgeSearchRequest) -> tuple[RetrievalConfig, dict[str, Any]]:
    base = (
        RetrievalConfig.model_validate(primary_kb.retrieval_config_json)
        if (primary_kb and primary_kb.retrieval_config_json)
        else RetrievalConfig()
    )
    overrides = {
        k: v
        for k, v in {
            "vector_weight": req.vector_weight, "keyword_weight": req.keyword_weight, "rrf_k": req.rrf_k,
            "top_k": req.top_k, "candidate_k": req.candidate_k, "score_threshold": req.score_threshold,
            "keyword_strategy": req.keyword_strategy, "rerank_enabled": req.rerank, "rerank_top_n": req.rerank_top_n,
            "rerank_failure_policy": req.rerank_failure_policy, "deduplicate_by_document": req.deduplicate_by_document,
            "max_chunks_per_document": req.max_chunks_per_document, "retrieval_mode": req.retrieval_mode,
        }.items()
        if v is not None
    }
    cfg = base.model_copy(update=overrides)
    use_vec = req.use_vector if req.use_vector is not None else (cfg.retrieval_mode != "keyword_only")
    use_kw = req.use_keyword if req.use_keyword is not None else (cfg.retrieval_mode != "vector_only")
    use_sr = req.use_summary_routing if "use_summary_routing" in req.model_fields_set else cfg.use_summary_routing
    sr_policy = req.summary_trust_policy if "summary_trust_policy" in req.model_fields_set else cfg.summary_trust_policy
    opts = {
        "use_vector": use_vec, "use_keyword": use_kw, "top_k": cfg.top_k,
        "candidate_k": max(cfg.candidate_k, cfg.top_k * 3),
        "override_emb_id": req.embedding_model_id, "override_rr_id": req.rerank_model_id,
        "kb_rr_id": primary_kb.rerank_model_id if primary_kb else None,
        "strict_rerank": cfg.rerank_failure_policy == "strict",
        "use_summary_routing": bool(use_sr),
        "summary_trust_policy": sr_policy,
    }
    return cfg, opts


def _attach_hit_section_ids(db: Session, project_id: int, hits: list[Any]) -> None:
    """批量关联检索命中对应的唯一活跃阅读章节 ID（无精确匹配时保持 None，严禁伪造首个无关章节）。"""
    doc_ids = list({h.document_id for h in hits})
    if not doc_ids:
        return
    rows = db.execute(
        select(
            KnowledgeSection.id,
            KnowledgeSection.document_id,
            KnowledgeSection.document_version,
            KnowledgeSection.heading_path,
            KnowledgeSection.title,
        ).where(
            KnowledgeSection.project_id == project_id,
            KnowledgeSection.document_id.in_(doc_ids),
            KnowledgeSection.is_active.is_(True),
        )
    ).all()
    exact_map: dict[tuple[int, int, str], int | None] = {}
    for sec_id, doc_id, doc_ver, heading_path, title in rows:
        for key_text in (heading_path, title):
            if not key_text:
                continue
            k = (doc_id, doc_ver, key_text)
            if k not in exact_map:
                exact_map[k] = sec_id
            elif exact_map[k] != sec_id:
                # 存在重名章节无法唯一消歧时置 None，避免误跳无关章节
                exact_map[k] = None
    for hit in hits:
        if getattr(hit, "section_id", None) is not None:
            continue
        sec_path = (getattr(hit, "section_path", "") or "").strip()
        hit.section_id = exact_map.get((hit.document_id, hit.document_version, sec_path)) if sec_path else None


def _resolve_mode_label(*, effective_vector: bool, effective_keyword: bool, degraded: bool, rerank_status: str) -> str:
    if effective_vector and effective_keyword:
        mode = "hybrid_rrf"
    elif effective_vector:
        mode = "vector_only"
    else:
        mode = "keyword_only(degraded)" if degraded else "keyword_only"
    if rerank_status == "succeeded":
        return f"{mode}+rerank"
    if rerank_status == "lexical_fallback":
        return f"{mode}+rerank_lexical_fallback"
    return mode


def _run_rerank_stage(
    db: Session,
    *,
    org_id: int,
    query: str,
    fused: list[dict[str, Any]],
    cfg: RetrievalConfig,
    opts: dict[str, Any],
    strict_flag: bool,
    degraded_reason: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    meta: dict[str, Any] = {
        "status": "disabled", "model": None, "source": "unavailable", "ms": 0.0,
        "partial": False, "error": "", "count": 0,
    }
    if not cfg.rerank_enabled:
        return fused, meta, degraded_reason
    if not fused:
        meta["status"] = "skipped_no_candidates"
        return fused, meta, degraded_reason

    t_rr = time.perf_counter()
    fused, rr_out = apply_rerank(
        db, org_id=org_id, query=query, fused=fused,
        override_rerank_model_id=opts["override_rr_id"], kb_rerank_model_id=opts["kb_rr_id"],
        rerank_top_n=max(cfg.rerank_top_n, opts["top_k"]), strict_rerank=strict_flag,
    )
    meta.update({
        "status": rr_out.status, "source": rr_out.source,
        "ms": round((time.perf_counter() - t_rr) * 1000, 2),
        "partial": rr_out.partial, "error": rr_out.error_message, "count": rr_out.returned_count,
    })
    if rr_out.status in {"succeeded", "lexical_fallback"} and rr_out.model_name:
        meta["model"] = rr_out.model_name
    elif rr_out.status == "failed_degraded":
        meta["model"] = rr_out.model_name or None
        degraded_reason = degraded_reason or "rerank_failed_degraded"
    elif rr_out.status == "skipped_unconfigured":
        degraded_reason = degraded_reason or "rerank_model_not_configured"
    return fused, meta, degraded_reason


def _run_vector_stage(
    db: Session,
    *,
    org_id: int,
    req: KnowledgeSearchRequest,
    target_kbs: list[KnowledgeBase],
    cfg: RetrievalConfig,
    opts: dict[str, Any],
    where_sql: str,
    base_params: dict[str, Any],
    vec_chunks: int,
) -> dict[str, Any]:
    if not opts["use_vector"]:
        return {
            "vector_lists": [], "model_name": "disabled", "available": False, "vector_status": "disabled",
            "degraded_reason": None, "source": "unavailable", "fingerprint": "", "embed_ms": 0.0, "recall_ms": 0.0,
        }
    return run_grouped_vector_recall(
        db, org_id=org_id, query=req.query, target_kbs=target_kbs, cfg=cfg,
        override_model_id=opts["override_emb_id"], where_sql=where_sql, base_params=base_params,
        candidate_k=opts["candidate_k"], vec_coverage_count=vec_chunks,
    )


def _assemble_diagnostics_and_trace(
    *,
    auth: AuthContext,
    project_id: int,
    mode: str,
    target_kbs: list[KnowledgeBase],
    vec_out: dict[str, Any],
    rr_meta: dict[str, Any],
    keyword_count: int,
    fused_count: int,
    hits_count: int,
    vec_coverage_ratio: float,
    kw_ms: float,
    fusion_ms: float,
    total_ms: float,
    degraded_reason: str | None,
    summary_routing_trace: SummaryRoutingTraceOut | None = None,
) -> RetrievalDiagnosticsOut:
    vec_cand_cnt = sum(len(lst) for lst in vec_out["vector_lists"])
    diagnostics = RetrievalDiagnosticsOut(
        vector_status=vec_out["vector_status"], rerank_status=rr_meta["status"],
        effective_embedding_source=vec_out["source"], effective_rerank_source=rr_meta["source"],
        embedding_fingerprint=vec_out["fingerprint"],
        index_generations_queried=sorted({kb.active_index_generation for kb in target_kbs}),
        vector_candidates=vec_cand_cnt, keyword_candidates=keyword_count,
        fused_candidates=fused_count, reranked_candidates=rr_meta["count"],
        vector_coverage_ratio=vec_coverage_ratio, rerank_partial=rr_meta["partial"], rerank_error=rr_meta["error"],
        stage_timings_ms=StageTimingsOut(
            query_embedding_ms=vec_out["embed_ms"], vector_recall_ms=vec_out["recall_ms"],
            keyword_recall_ms=kw_ms, fusion_ms=fusion_ms, rerank_ms=rr_meta["ms"], total_ms=total_ms,
        ),
    )
    sr_summary = (
        {
            "enabled": True,
            "trust_policy": summary_routing_trace.trust_policy,
            "eligible_summary_count": summary_routing_trace.eligible_summary_count,
            "matched_hint_count": len(summary_routing_trace.matched_hints),
            "matched_summary_refs": [
                {"summary_id": h.summary_id, "revision_number": h.revision_number, "scope_type": h.scope_type}
                for h in summary_routing_trace.matched_hints[:8]
            ],
            "candidate_doc_count": len(summary_routing_trace.candidate_doc_ids),
            "boosted_hit_count": summary_routing_trace.boosted_hit_count,
            "fallback_used": summary_routing_trace.fallback_used,
            "routing_ms": summary_routing_trace.routing_ms,
        }
        if summary_routing_trace is not None
        else {"enabled": False}
    )
    TraceRecorder(name="knowledge.hybrid_search", user_id=auth.user_id, project_id=project_id).log_event(
        "rag.search.completed",
        {
            "retrieval_mode": mode, "vector_status": vec_out["vector_status"], "rerank_status": rr_meta["status"],
            "embedding_model": vec_out["model_name"], "rerank_model": rr_meta["model"] or "",
            "vector_candidates": vec_cand_cnt, "keyword_candidates": keyword_count, "returned_hits": hits_count,
            "stage_timings_ms": diagnostics.stage_timings_ms.model_dump(), "degraded_reason": degraded_reason or "",
            "summary_routing": sr_summary,
        },
    )
    return diagnostics


def _run_summary_routing_stage(
    db: Session,
    *,
    project_id: int,
    req: KnowledgeSearchRequest,
    target_kbs: list[KnowledgeBase],
    fused: list[dict[str, Any]],
    use_summary_routing: bool = False,
    summary_trust_policy: Any = "approved_only",
) -> tuple[list[dict[str, Any]], SummaryRoutingTraceOut | None]:
    """可选层级摘要路由阶段（默认关闭）：仅温和加权已授权原始候选，绝不裁剪原始召回语料。"""
    if not use_summary_routing:
        return fused, None
    routing = compute_summary_routing_hints(
        db,
        project_id,
        req.query,
        knowledge_base_ids=[kb.id for kb in target_kbs] or None,
        trust_policy=summary_trust_policy,
    )
    fused, boosted_count = apply_summary_routing_boost(fused, hint_document_ids=routing.hint_document_ids)
    trace = SummaryRoutingTraceOut(
        enabled=True,
        trust_policy=summary_trust_policy,
        eligible_summary_count=routing.eligible_summary_count,
        matched_hints=list(routing.hints),
        candidate_doc_ids=list(routing.hint_document_ids),
        candidate_section_ids=list(routing.hint_section_ids),
        boosted_hit_count=boosted_count,
        fallback_used=routing.fallback_used,
        routing_ms=routing.routing_ms,
    )
    return fused, trace


def hybrid_search(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: KnowledgeSearchRequest,
    *,
    strict_rerank: bool = False,
) -> AgentKnowledgeSearchResponse:
    """执行项目级多知识库混合检索，返回带分阶段耗时、状态诊断、分数解释与引用的标准响应。"""
    t0 = time.perf_counter()
    org_id, role = require_project_role(db, auth, project_id, min_role="viewer")
    target_kbs = resolve_target_kbs(db, project_id=project_id, kb_id=req.knowledge_base_id, kb_ids=req.knowledge_base_ids)
    cfg, opts = _resolve_effective_config(target_kbs[0] if target_kbs else None, req)
    where_sql, base_params = build_common_filters(project_id=project_id, req=req, target_kbs=target_kbs)
    _total_chunks, vec_chunks, vec_coverage_ratio = compute_vector_coverage(db, where_sql=where_sql, base_params=base_params)

    vec_out = _run_vector_stage(
        db, org_id=org_id, req=req, target_kbs=target_kbs, cfg=cfg, opts=opts,
        where_sql=where_sql, base_params=base_params, vec_chunks=vec_chunks,
    )
    effective_vector = bool(opts["use_vector"] and vec_out["available"])
    degraded_to_keyword = bool(opts["use_vector"] and opts["use_keyword"] and not vec_out["available"])
    effective_keyword = bool(opts["use_keyword"] or degraded_to_keyword)

    t_kw = time.perf_counter()
    keyword_rows = (
        keyword_recall_sql(db, where_sql=where_sql, base_params=base_params, query=req.query, strategy=cfg.keyword_strategy, limit=opts["candidate_k"])
        if effective_keyword
        else []
    )
    kw_ms = round((time.perf_counter() - t_kw) * 1000, 2) if effective_keyword else 0.0

    t_fuse = time.perf_counter()
    fused = fuse_rrf_candidates(
        vector_lists=vec_out["vector_lists"], keyword_rows=keyword_rows, cfg=cfg,
        use_vector=effective_vector, use_keyword=effective_keyword,
    )
    fusion_ms = round((time.perf_counter() - t_fuse) * 1000, 2)

    fused, summary_routing_trace = _run_summary_routing_stage(
        db, project_id=project_id, req=req, target_kbs=target_kbs, fused=fused,
        use_summary_routing=bool(opts["use_summary_routing"]),
        summary_trust_policy=opts["summary_trust_policy"],
    )
    fused, rr_meta, degraded_reason = _run_rerank_stage(
        db, org_id=org_id, query=req.query, fused=fused, cfg=cfg, opts=opts,
        strict_flag=strict_rerank or opts["strict_rerank"], degraded_reason=vec_out["degraded_reason"],
    )
    hits = assemble_search_hits(
        fused, project_id=project_id, role=role, top_k=opts["top_k"], score_threshold=cfg.score_threshold,
        dedup_by_doc=cfg.deduplicate_by_document, max_chunks_per_document=cfg.max_chunks_per_document,
    )
    _attach_hit_section_ids(db, project_id, hits)
    total_ms = round((time.perf_counter() - t0) * 1000, 2)
    mode = _resolve_mode_label(
        effective_vector=effective_vector, effective_keyword=effective_keyword,
        degraded=degraded_to_keyword, rerank_status=rr_meta["status"],
    )
    diagnostics = _assemble_diagnostics_and_trace(
        auth=auth, project_id=project_id, mode=mode, target_kbs=target_kbs, vec_out=vec_out, rr_meta=rr_meta,
        keyword_count=len(keyword_rows), fused_count=len(fused), hits_count=len(hits),
        vec_coverage_ratio=vec_coverage_ratio, kw_ms=kw_ms, fusion_ms=fusion_ms, total_ms=total_ms,
        degraded_reason=degraded_reason, summary_routing_trace=summary_routing_trace,
    )
    return AgentKnowledgeSearchResponse(
        project_id=project_id, query=req.query, total_hits=len(hits), retrieval_mode=mode,
        embedding_model=vec_out["model_name"], rerank_model=rr_meta["model"],
        vector_available=vec_out["available"], degraded_reason=degraded_reason,
        latency_ms=total_ms, diagnostics=diagnostics, summary_routing_trace=summary_routing_trace, hits=hits,
    )
