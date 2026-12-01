"""混合检索召回层（PostgreSQL pgvector 向量召回 + GIN TSVECTOR/pg_trgm 中文关键词召回）。"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.modules.knowledge.chunking import tokenize_chinese_and_code
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.schemas import KnowledgeSearchRequest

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


def build_common_filters(
    *,
    project_id: int,
    req: KnowledgeSearchRequest,
) -> tuple[str, dict[str, Any]]:
    """构建项目与多维元数据过滤 SQL 条件。"""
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


def vector_recall_sql(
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


def keyword_recall_sql(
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
    elif tsq:
        match_cond = (
            "(kc.search_tsv @@ to_tsquery('simple', :tsq) "
            "OR similarity(kc.search_tokens, :q_tokens_str) > 0.08)"
        )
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


def resolve_active_kb(db: Session, project_id: int, kb_id: int | None) -> KnowledgeBase | None:
    """解析当前检索生效的知识库配置。"""
    if kb_id is not None:
        kb = db.get(KnowledgeBase, kb_id)
        if kb is not None and kb.project_id == project_id and kb.deleted_at is None:
            return kb
        return None
    return db.scalar(
        select(KnowledgeBase)
        .where(KnowledgeBase.project_id == project_id, KnowledgeBase.deleted_at.is_(None))
        .order_by(KnowledgeBase.is_default.desc(), KnowledgeBase.id.asc())
        .limit(1)
    )
