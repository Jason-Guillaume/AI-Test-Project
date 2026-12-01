"""真正的语义向量 + 中文关键词混合检索引擎（PostgreSQL pgvector + GIN TSVECTOR + pg_trgm + RRF + Rerank）。

核心链路：
1. 强制校验项目权限（project_id 隔离，防止跨项目越权检索）；
2. 向量语义召回：pgvector `<=>` 余弦距离检索（匹配多维度 partial expression HNSW 索引）；
3. 中文关键词召回：jieba 分词 + PostgreSQL GIN `search_tsv @@ to_tsquery('simple', ...)` + `pg_trgm` 模糊兜底；
4. RRF（Reciprocal Rank Fusion）多路结果融合；
5. 可选 Rerank 模型重排序（接入统一 ModelConfig 契约）；
6. 相关性阈值过滤、来源/内容去重、Top-K 截断与来源引用（Citation）组装；
7. 全部返回片段强制标注 `trust_level = "UNTRUSTED_KNOWLEDGE"` 与 `permission_scope`。
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.chunking import tokenize_chinese_and_code
from app.modules.knowledge.embedding import embed_texts
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.reranking import rerank_documents
from app.modules.knowledge.schemas import (
    AgentKnowledgeSearchResponse,
    KnowledgeCitation,
    KnowledgeHitOut,
    KnowledgeSearchRequest,
    RetrievalConfig,
)

logger = logging.getLogger(__name__)

# 与 0004 迁移中创建的 HNSW 局部表达式索引维度保持一致
HNSW_INDEXED_DIMS = frozenset({256, 384, 768, 1024, 1536})
_TSQUERY_SAFE_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9_]")


def _format_vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.8f}" for v in vec) + "]"


def _build_or_tsquery(tokens: list[str]) -> str:
    cleaned: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        safe = _TSQUERY_SAFE_RE.sub("", tok).strip()
        if safe and safe not in seen:
            seen.add(safe)
            cleaned.append(safe)
    return " | ".join(cleaned[:24])


def _build_common_filters(
    *,
    project_id: int,
    req: KnowledgeSearchRequest,
) -> tuple[str, dict[str, Any]]:
    clauses = [
        "kc.project_id = :project_id",
        "kc.is_active = true",
        "kd.deleted_at IS NULL",
        "kd.index_status = 'indexed'",
    ]
    params: dict[str, Any] = {"project_id": project_id}

    if req.knowledge_base_id is not None:
        clauses.append("kc.knowledge_base_id = :kb_id")
        params["kb_id"] = req.knowledge_base_id
    if req.categories:
        clauses.append("kd.category = ANY(:categories)")
        params["categories"] = list(req.categories)
    if req.source_types:
        clauses.append("kd.source_type = ANY(:source_types)")
        params["source_types"] = list(req.source_types)
    if req.metadata_filters:
        clauses.append("kc.metadata_json @> CAST(:meta_filter AS jsonb)")
        params["meta_filter"] = json.dumps(req.metadata_filters, ensure_ascii=False)

    return " AND ".join(clauses), params


def _vector_recall_sql(
    db: Session,
    *,
    where_sql: str,
    base_params: dict[str, Any],
    query_vec: list[float],
    dim: int,
    limit: int,
) -> list[dict[str, Any]]:
    """执行 pgvector 语义向量召回，自动匹配 HNSW 表达式索引。"""
    vec_literal = _format_vector_literal(query_vec)
    if dim in HNSW_INDEXED_DIMS:
        dist_expr = f"(kc.embedding::vector({dim}) <=> CAST(:qvec AS vector({dim})))"
    else:
        dist_expr = "(kc.embedding <=> CAST(:qvec AS vector))"

    sql = text(
        f"""
        SELECT
            kc.id AS chunk_id,
            kc.document_id,
            kc.knowledge_base_id,
            kc.version_number,
            kc.chunk_index,
            kc.content,
            kc.content_hash,
            kc.section_path,
            kc.page_number,
            kc.chunk_type,
            kd.title,
            kd.category,
            kd.source_type,
            kd.source_origin,
            kd.source_ref,
            GREATEST(0.0, 1.0 - {dist_expr}) AS vec_score
        FROM knowledge_chunks kc
        JOIN knowledge_documents kd ON kd.id = kc.document_id
        WHERE {where_sql}
          AND kc.embedding IS NOT NULL
          AND kc.embedding_dim = :dim
        ORDER BY {dist_expr} ASC
        LIMIT :limit
        """
    )
    params = {**base_params, "qvec": vec_literal, "dim": dim, "limit": limit}
    rows = db.execute(sql, params).mappings().all()
    return [dict(r) for r in rows]


def _keyword_recall_sql(
    db: Session,
    *,
    where_sql: str,
    base_params: dict[str, Any],
    query: str,
    strategy: str,
    limit: int,
) -> list[dict[str, Any]]:
    """执行 PostgreSQL 中文关键词召回（GIN TSVECTOR 全文检索 + pg_trgm 相似度）。"""
    q_tokens = tokenize_chinese_and_code(query)
    tsq = _build_or_tsquery(q_tokens)
    q_tokens_str = " ".join(q_tokens) if q_tokens else query.strip().lower()

    if strategy == "fts_only":
        if not tsq:
            return []
        match_cond = "kc.search_tsv @@ to_tsquery('simple', :tsq)"
        score_expr = "ts_rank_cd(kc.search_tsv, to_tsquery('simple', :tsq))"
    elif strategy == "trgm_only":
        match_cond = "similarity(kc.search_tokens, :q_tokens_str) > 0.05"
        score_expr = "similarity(kc.search_tokens, :q_tokens_str)"
    else:
        # hybrid_fts_trgm：优先命中 GIN 全文索引，同时用 pg_trgm 兜底专有名词/路径/错误码
        if tsq:
            match_cond = "(kc.search_tsv @@ to_tsquery('simple', :tsq) OR similarity(kc.search_tokens, :q_tokens_str) > 0.08)"
            score_expr = (
                "(COALESCE(ts_rank_cd(kc.search_tsv, to_tsquery('simple', :tsq)), 0.0) * 0.75 "
                "+ COALESCE(similarity(kc.search_tokens, :q_tokens_str), 0.0) * 0.25)"
            )
        else:
            match_cond = "similarity(kc.search_tokens, :q_tokens_str) > 0.05"
            score_expr = "similarity(kc.search_tokens, :q_tokens_str)"

    sql = text(
        f"""
        SELECT
            kc.id AS chunk_id,
            kc.document_id,
            kc.knowledge_base_id,
            kc.version_number,
            kc.chunk_index,
            kc.content,
            kc.content_hash,
            kc.section_path,
            kc.page_number,
            kc.chunk_type,
            kd.title,
            kd.category,
            kd.source_type,
            kd.source_origin,
            kd.source_ref,
            {score_expr} AS kw_score
        FROM knowledge_chunks kc
        JOIN knowledge_documents kd ON kd.id = kc.document_id
        WHERE {where_sql}
          AND {match_cond}
        ORDER BY kw_score DESC
        LIMIT :limit
        """
    )
    params = {**base_params, "tsq": tsq, "q_tokens_str": q_tokens_str, "limit": limit}
    rows = db.execute(sql, params).mappings().all()
    return [dict(r) for r in rows]


def _resolve_active_kb(db: Session, project_id: int, kb_id: int | None) -> KnowledgeBase | None:
    if kb_id is not None:
        kb = db.get(KnowledgeBase, kb_id)
        if kb is not None and kb.project_id == project_id and kb.deleted_at is None:
            return kb
        return None
    from sqlalchemy import select

    return db.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None))
        .order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.id.asc())
        .limit(1)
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

    kb = _resolve_active_kb(db, project_id, req.knowledge_base_id)
    cfg = RetrievalConfig.model_validate(kb.retrieval_config_json) if (kb and kb.retrieval_config_json) else RetrievalConfig()

    embedding_model_id = req.embedding_model_id if req.embedding_model_id is not None else (kb.embedding_model_id if kb else None)
    rerank_model_id = req.rerank_model_id if req.rerank_model_id is not None else (kb.rerank_model_id if kb else None)
    keyword_strategy = req.keyword_strategy or cfg.keyword_strategy
    rerank_enabled = req.rerank if req.rerank is not None else cfg.rerank_enabled
    score_threshold = req.score_threshold if req.score_threshold is not None else cfg.score_threshold
    dedup_by_doc = req.deduplicate_by_document if req.deduplicate_by_document is not None else cfg.deduplicate_by_document
    candidate_k = max(cfg.candidate_k, req.top_k * 3)

    where_sql, base_params = _build_common_filters(project_id=project_id, req=req)

    # 1. 向量召回
    vector_rows: list[dict[str, Any]] = []
    used_embedding_model = "disabled"
    if req.use_vector:
        emb_res = embed_texts(
            db,
            organization_id=org_id,
            texts=[req.query],
            model_config_id=embedding_model_id,
            default_dim=cfg.embedding_dim,
        )
        used_embedding_model = emb_res.model_name
        if emb_res.vectors:
            vector_rows = _vector_recall_sql(
                db,
                where_sql=where_sql,
                base_params=base_params,
                query_vec=emb_res.vectors[0],
                dim=emb_res.dimension,
                limit=candidate_k,
            )

    # 2. 中文关键词召回
    keyword_rows: list[dict[str, Any]] = []
    if req.use_keyword:
        keyword_rows = _keyword_recall_sql(
            db,
            where_sql=where_sql,
            base_params=base_params,
            query=req.query,
            strategy=keyword_strategy,
            limit=candidate_k,
        )

    # 3. RRF（Reciprocal Rank Fusion）多路融合
    candidates: dict[int, dict[str, Any]] = {}
    rrf_k = cfg.rrf_k
    w_vec = cfg.vector_weight if req.use_vector else 0.0
    w_kw = cfg.keyword_weight if req.use_keyword else 0.0
    weight_sum = (w_vec + w_kw) or 1.0
    max_possible_rrf = weight_sum / (rrf_k + 1)

    for rank, row in enumerate(vector_rows, start=1):
        cid = int(row["chunk_id"])
        entry = candidates.setdefault(
            cid,
            {**row, "vector_score": 0.0, "keyword_score": 0.0, "rrf_raw": 0.0},
        )
        entry["vector_score"] = round(float(row["vec_score"]), 6)
        entry["rrf_raw"] += w_vec / (rrf_k + rank)

    for rank, row in enumerate(keyword_rows, start=1):
        cid = int(row["chunk_id"])
        entry = candidates.setdefault(
            cid,
            {**row, "vector_score": 0.0, "keyword_score": 0.0, "rrf_raw": 0.0},
        )
        entry["keyword_score"] = round(float(row["kw_score"]), 6)
        entry["rrf_raw"] += w_kw / (rrf_k + rank)

    fused = list(candidates.values())
    for item in fused:
        # RRF 相对排名融合度 × 绝对向量/关键词信号强度，避免低相关噪声因排第 1 而虚高到 1.0
        rrf_norm = item["rrf_raw"] / max_possible_rrf if max_possible_rrf > 0 else 0.0
        abs_signal = max(item["vector_score"], min(1.0, item["keyword_score"] * 2.0))
        item["recall_score"] = round(min(1.0, rrf_norm * 0.65 + abs_signal * 0.35), 6)
        item["final_score"] = item["recall_score"]
        item["rerank_score"] = None

    fused.sort(key=lambda x: (x["recall_score"], x["vector_score"], x["keyword_score"]), reverse=True)

    # 4. 可选 Rerank 重排序
    used_rerank_model: str | None = None
    if rerank_enabled and fused:
        rerank_pool = fused[: min(cfg.rerank_top_n, len(fused))]
        rr_out = rerank_documents(
            db,
            organization_id=org_id,
            query=req.query,
            documents=[c["content"] for c in rerank_pool],
            model_config_id=rerank_model_id,
            top_n=len(rerank_pool),
            allow_fallback=not strict_rerank,
        )
        used_rerank_model = rr_out.model_name
        if rr_out.scores_by_index:
            for idx, item in enumerate(rerank_pool):
                if idx in rr_out.scores_by_index:
                    item["rerank_score"] = round(float(rr_out.scores_by_index[idx]), 6)
                    item["final_score"] = item["rerank_score"]
            rerank_pool.sort(key=lambda x: (x["final_score"], x["recall_score"]), reverse=True)
            fused = rerank_pool + fused[len(rerank_pool) :]

    # 5. 相关性阈值过滤、内容/来源去重与 Top-K 截断
    seen_hashes: set[str] = set()
    doc_counter: dict[int, int] = {}
    hits: list[KnowledgeHitOut] = []

    for item in fused:
        if item["final_score"] < score_threshold:
            continue
        chash = item.get("content_hash") or ""
        if chash and chash in seen_hashes:
            continue
        did = int(item["document_id"])
        if dedup_by_doc and doc_counter.get(did, 0) >= 1:
            continue
        if not dedup_by_doc and doc_counter.get(did, 0) >= cfg.max_chunks_per_document:
            continue

        if chash:
            seen_hashes.add(chash)
        doc_counter[did] = doc_counter.get(did, 0) + 1

        sec = item.get("section_path") or ""
        page = item.get("page_number")
        loc_parts = [f"v{item['version_number']}"]
        if page is not None:
            loc_parts.append(f"p.{page}")
        if sec:
            loc_parts.append(sec)
        citation_label = f"[{item['title']} ({' / '.join(loc_parts)})#chunk-{item['chunk_index']}]"
        perm_scope = f"project:{project_id}:kb:{item['knowledge_base_id'] or 'default'}:role:{role}"

        hits.append(
            KnowledgeHitOut(
                document_id=did,
                document_version=int(item["version_number"]),
                chunk_id=int(item["chunk_id"]),
                knowledge_base_id=item["knowledge_base_id"],
                title=item["title"],
                category=item["category"],
                source_type=item["source_type"],
                source_ref=item["source_ref"],
                section_path=sec,
                page_number=page,
                chunk_type=item["chunk_type"],
                content=item["content"],
                score=round(float(item["final_score"]), 6),
                recall_score=round(float(item["recall_score"]), 6),
                vector_score=round(float(item["vector_score"]), 6),
                keyword_score=round(float(item["keyword_score"]), 6),
                rerank_score=item["rerank_score"],
                permission_scope=perm_scope,
                citation=KnowledgeCitation(
                    document_id=did,
                    document_title=item["title"],
                    document_version=int(item["version_number"]),
                    chunk_id=int(item["chunk_id"]),
                    chunk_index=int(item["chunk_index"]),
                    source_type=item["source_type"],
                    source_origin=item["source_origin"],
                    source_ref=item["source_ref"],
                    section_path=sec,
                    page_number=page,
                    citation_label=citation_label,
                ),
                trust_level="UNTRUSTED_KNOWLEDGE",
            )
        )
        if len(hits) >= req.top_k:
            break

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    mode = (
        "hybrid_rrf"
        if (req.use_vector and req.use_keyword)
        else ("vector_only" if req.use_vector else "keyword_only")
    )
    if used_rerank_model:
        mode = f"{mode}+rerank"

    logger.info(
        "知识混合检索 project_id=%s kb_id=%s mode=%s query=%r vec_hits=%d kw_hits=%d returned=%d latency_ms=%.2f",
        project_id,
        req.knowledge_base_id,
        mode,
        req.query[:60],
        len(vector_rows),
        len(keyword_rows),
        len(hits),
        elapsed_ms,
    )

    return AgentKnowledgeSearchResponse(
        project_id=project_id,
        query=req.query,
        total_hits=len(hits),
        retrieval_mode=mode,
        embedding_model=used_embedding_model,
        rerank_model=used_rerank_model,
        latency_ms=elapsed_ms,
        hits=hits,
    )
