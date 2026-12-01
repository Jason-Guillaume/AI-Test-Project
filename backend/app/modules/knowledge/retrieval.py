"""真正的语义向量 + 中文关键词混合检索引擎（PostgreSQL pgvector + GIN TSVECTOR + pg_trgm + RRF + Rerank）。

核心链路：
1. 强制校验项目权限（project_id 隔离，防止跨项目越权检索）；
2. 向量语义召回：pgvector `<=>` 余弦距离检索；正式环境未配置真实 Embedding 模型时不伪造向量，
   明确返回 `vector_available=False` 与 `degraded_reason="embedding_model_not_configured"` 并降级为中文关键词检索；
3. 中文关键词召回：jieba 分词 + PostgreSQL GIN `search_tsv @@ to_tsquery('simple', ...)` + `pg_trgm` 模糊兜底；
4. RRF（Reciprocal Rank Fusion）多路结果融合；
5. 可选 Rerank 模型重排序；
6. 相关性阈值过滤、来源/内容去重、Top-K 截断与来源引用（Citation）组装。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.embedding import embed_texts
from app.modules.knowledge.retrieval_fusion import (
    apply_rerank,
    assemble_search_hits,
    fuse_rrf_candidates,
)
from app.modules.knowledge.retrieval_recall import (
    HNSW_INDEXED_DIMS,
    build_common_filters,
    keyword_recall_sql,
    resolve_active_kb,
    vector_recall_sql,
)
from app.modules.knowledge.schemas import (
    AgentKnowledgeSearchResponse,
    KnowledgeSearchRequest,
    RetrievalConfig,
)

logger = logging.getLogger(__name__)

__all__ = [
    "HNSW_INDEXED_DIMS",
    "hybrid_search",
]


def _run_vector_recall(
    db: Session,
    *,
    org_id: int,
    req: KnowledgeSearchRequest,
    cfg: RetrievalConfig,
    embedding_model_id: int | None,
    where_sql: str,
    base_params: dict[str, Any],
    candidate_k: int,
) -> tuple[list[dict[str, Any]], str, bool, str | None]:
    if not req.use_vector:
        return [], "disabled", True, None

    emb_res = embed_texts(
        db,
        organization_id=org_id,
        texts=[req.query],
        model_config_id=embedding_model_id,
        default_dim=cfg.embedding_dim,
    )
    if not emb_res.vector_available:
        reason = emb_res.degraded_reason or "embedding_model_not_configured"
        logger.warning("向量检索不可用，降级为中文关键词检索：reason=%s", reason)
        return [], "unavailable", False, reason

    if not emb_res.vectors:
        return [], emb_res.model_name, True, None

    rows = vector_recall_sql(
        db,
        where_sql=where_sql,
        base_params=base_params,
        query_vec=emb_res.vectors[0],
        dim=emb_res.dimension,
        limit=candidate_k,
    )
    return rows, emb_res.model_name, True, None


def _resolve_retrieval_mode(
    *, effective_vector: bool, effective_keyword: bool, degraded: bool, used_rerank_model: str | None
) -> str:
    if effective_vector and effective_keyword:
        mode = "hybrid_rrf"
    elif effective_vector:
        mode = "vector_only"
    else:
        mode = "keyword_only(degraded)" if degraded else "keyword_only"
    return f"{mode}+rerank" if used_rerank_model else mode


def _resolve_search_options(kb: Any, req: KnowledgeSearchRequest) -> tuple[RetrievalConfig, dict[str, Any]]:
    cfg = RetrievalConfig.model_validate(kb.retrieval_config_json) if (kb and kb.retrieval_config_json) else RetrievalConfig()
    opts = {
        "embedding_model_id": req.embedding_model_id if req.embedding_model_id is not None else (kb.embedding_model_id if kb else None),
        "rerank_model_id": req.rerank_model_id if req.rerank_model_id is not None else (kb.rerank_model_id if kb else None),
        "keyword_strategy": req.keyword_strategy or cfg.keyword_strategy,
        "rerank_enabled": req.rerank if req.rerank is not None else cfg.rerank_enabled,
        "score_threshold": req.score_threshold if req.score_threshold is not None else cfg.score_threshold,
        "dedup_by_doc": req.deduplicate_by_document if req.deduplicate_by_document is not None else cfg.deduplicate_by_document,
        "candidate_k": max(cfg.candidate_k, req.top_k * 3),
    }
    return cfg, opts


def _execute_dual_recall(
    db: Session,
    *,
    org_id: int,
    req: KnowledgeSearchRequest,
    cfg: RetrievalConfig,
    opts: dict[str, Any],
    where_sql: str,
    base_params: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str, bool, str | None, bool, bool]:
    vector_rows, used_embedding_model, vector_available, degraded_reason = _run_vector_recall(
        db,
        org_id=org_id,
        req=req,
        cfg=cfg,
        embedding_model_id=opts["embedding_model_id"],
        where_sql=where_sql,
        base_params=base_params,
        candidate_k=opts["candidate_k"],
    )
    effective_vector = req.use_vector and vector_available
    effective_keyword = req.use_keyword or (req.use_vector and not vector_available)
    keyword_rows = (
        keyword_recall_sql(
            db,
            where_sql=where_sql,
            base_params=base_params,
            query=req.query,
            strategy=opts["keyword_strategy"],
            limit=opts["candidate_k"],
        )
        if effective_keyword
        else []
    )
    return (
        vector_rows,
        keyword_rows,
        used_embedding_model,
        vector_available,
        degraded_reason,
        effective_vector,
        effective_keyword,
    )


def hybrid_search(
    db: Session,
    auth: AuthContext,
    project_id: int,
    req: KnowledgeSearchRequest,
    *,
    strict_rerank: bool = False,
) -> AgentKnowledgeSearchResponse:
    """执行项目级混合检索，返回带评分明细、权限范围与完整引用的标准响应。"""
    t0 = time.perf_counter()
    org_id, role = require_project_role(db, auth, project_id, min_role="viewer")
    kb = resolve_active_kb(db, project_id, req.knowledge_base_id)
    cfg, opts = _resolve_search_options(kb, req)

    where_sql, base_params = build_common_filters(project_id=project_id, req=req)
    (
        vector_rows,
        keyword_rows,
        used_embedding_model,
        vector_available,
        degraded_reason,
        effective_vector,
        effective_keyword,
    ) = _execute_dual_recall(
        db, org_id=org_id, req=req, cfg=cfg, opts=opts, where_sql=where_sql, base_params=base_params
    )

    fused = fuse_rrf_candidates(
        vector_rows=vector_rows,
        keyword_rows=keyword_rows,
        cfg=cfg,
        use_vector=effective_vector,
        use_keyword=effective_keyword,
    )
    used_rerank_model: str | None = None
    if opts["rerank_enabled"] and fused:
        fused, used_rerank_model = apply_rerank(
            db,
            org_id=org_id,
            query=req.query,
            fused=fused,
            rerank_model_id=opts["rerank_model_id"],
            rerank_top_n=cfg.rerank_top_n,
            strict_rerank=strict_rerank,
        )

    hits = assemble_search_hits(
        fused,
        project_id=project_id,
        role=role,
        top_k=req.top_k,
        score_threshold=opts["score_threshold"],
        dedup_by_doc=opts["dedup_by_doc"],
        max_chunks_per_document=cfg.max_chunks_per_document,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    mode = _resolve_retrieval_mode(
        effective_vector=effective_vector,
        effective_keyword=effective_keyword,
        degraded=not vector_available,
        used_rerank_model=used_rerank_model,
    )
    logger.info(
        "知识混合检索 project_id=%s kb_id=%s mode=%s vector_available=%s vec=%d kw=%d hits=%d latency_ms=%.2f",
        project_id, req.knowledge_base_id, mode, vector_available, len(vector_rows), len(keyword_rows), len(hits), elapsed_ms,
    )
    return AgentKnowledgeSearchResponse(
        project_id=project_id,
        query=req.query,
        total_hits=len(hits),
        retrieval_mode=mode,
        embedding_model=used_embedding_model,
        rerank_model=used_rerank_model,
        vector_available=vector_available,
        degraded_reason=degraded_reason,
        latency_ms=elapsed_ms,
        hits=hits,
    )
