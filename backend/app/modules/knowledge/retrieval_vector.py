"""多知识库异构 Embedding 分组向量召回模块（同模型单次查询向量化 + 指纹/维度/代际严格隔离）。"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from app.modules.knowledge.embedding import (
    EmbeddingServiceError,
    embed_texts_with_record,
    resolve_effective_embedding_model,
)
from app.modules.knowledge.model_lookup import ModelConfigRecord
from app.modules.knowledge.models import KnowledgeBase
from app.modules.knowledge.retrieval_recall import vector_recall_sql
from app.modules.knowledge.schemas import RetrievalConfig

logger = logging.getLogger(__name__)


def _resolve_kb_embedding_group(
    db: Session, *, org_id: int, kb: KnowledgeBase, override_model_id: int | None
) -> tuple[ModelConfigRecord | None, str, str, int | None]:
    """为单个知识库解析与当前活跃代际冻结指纹一致的 Embedding 模型。"""
    if override_model_id is not None:
        cfg, src = resolve_effective_embedding_model(db, organization_id=org_id, override_model_id=override_model_id)
        return cfg, src, kb.active_embedding_fingerprint, kb.active_embedding_dim
    if kb.active_embedding_model_id is not None and kb.active_embedding_fingerprint:
        try:
            frozen_cfg, _ = resolve_effective_embedding_model(
                db, organization_id=org_id, override_model_id=kb.active_embedding_model_id
            )
            if frozen_cfg is not None:
                src = "kb" if kb.embedding_model_id == frozen_cfg.id else "org_default"
                return frozen_cfg, src, kb.active_embedding_fingerprint, kb.active_embedding_dim
        except Exception:  # noqa: BLE001
            pass
    cfg, src = resolve_effective_embedding_model(db, organization_id=org_id, kb_model_id=kb.embedding_model_id)
    return cfg, src, kb.active_embedding_fingerprint, kb.active_embedding_dim


def _build_vector_outcome(
    *,
    vector_lists: list[list[dict[str, Any]]],
    used_models: list[str],
    used_fps: list[str],
    first_source: str,
    mismatch_detected: bool,
    vec_coverage_count: int,
    embed_ms_total: float,
    recall_ms_total: float,
) -> dict[str, Any]:
    total_vec_hits = sum(len(lst) for lst in vector_lists)
    if mismatch_detected and total_vec_hits == 0:
        v_status, degraded, available = "fingerprint_mismatch", "embedding_fingerprint_mismatch", False
    elif vec_coverage_count == 0:
        v_status, degraded, available = "unavailable", "no_indexed_vectors", False
    elif total_vec_hits == 0:
        v_status, degraded, available = "zero_hits", None, True
    else:
        v_status, degraded, available = "succeeded", None, True
    return {
        "vector_lists": vector_lists,
        "model_name": ",".join(dict.fromkeys(used_models)) or "unavailable",
        "available": available,
        "vector_status": v_status,
        "degraded_reason": degraded,
        "source": first_source,
        "fingerprint": ",".join(dict.fromkeys(used_fps)),
        "embed_ms": round(embed_ms_total, 2),
        "recall_ms": round(recall_ms_total, 2),
    }


def run_grouped_vector_recall(
    db: Session,
    *,
    org_id: int,
    query: str,
    target_kbs: list[KnowledgeBase],
    cfg: RetrievalConfig,
    override_model_id: int | None,
    where_sql: str,
    base_params: dict[str, Any],
    candidate_k: int,
    vec_coverage_count: int,
) -> dict[str, Any]:
    """按兼容 Embedding 模型分组：每组仅调用一次 Query Embedding，且严格按指纹+维度+代际检索。"""
    groups: dict[tuple[int, str], list[tuple[KnowledgeBase, ModelConfigRecord, str, str, int | None]]] = defaultdict(list)
    first_source = "unavailable"
    for kb in target_kbs:
        rec, src, frozen_fp, frozen_dim = _resolve_kb_embedding_group(
            db, org_id=org_id, kb=kb, override_model_id=override_model_id
        )
        if rec is None:
            continue
        if first_source == "unavailable":
            first_source = src
        groups[(rec.id, frozen_fp)].append((kb, rec, src, frozen_fp, frozen_dim))

    if not groups:
        return {
            "vector_lists": [], "model_name": "unavailable", "available": False,
            "vector_status": "unavailable", "degraded_reason": "embedding_model_not_configured",
            "source": "unavailable", "fingerprint": "", "embed_ms": 0.0, "recall_ms": 0.0,
        }

    vector_lists: list[list[dict[str, Any]]] = []
    used_models: list[str] = []
    used_fps: list[str] = []
    embed_ms_total, recall_ms_total, mismatch_detected = 0.0, 0.0, False
    query_vec_cache: dict[int, Any] = {}

    for (_mid, frozen_fp), entries in groups.items():
        rec, src, frozen_dim = entries[0][1], entries[0][2], entries[0][4]
        if rec.id not in query_vec_cache:
            t_emb = time.perf_counter()
            try:
                query_vec_cache[rec.id] = embed_texts_with_record(
                    rec, [query], source=src, default_dim=(frozen_dim or cfg.embedding_dim)
                )
            except EmbeddingServiceError as exc:
                logger.warning("查询向量化失败，降级为关键词检索：%s", exc.message)
                return {
                    "vector_lists": [], "model_name": rec.model_id, "available": False,
                    "vector_status": "failed_degraded", "degraded_reason": f"embedding_call_failed:{exc.error_category}",
                    "source": src, "fingerprint": frozen_fp,
                    "embed_ms": round((time.perf_counter() - t_emb) * 1000, 2), "recall_ms": recall_ms_total,
                }
            embed_ms_total += round((time.perf_counter() - t_emb) * 1000, 2)

        emb_res = query_vec_cache[rec.id]
        if not emb_res.vector_available or not emb_res.vectors:
            continue
        used_models.append(emb_res.model_name)
        if frozen_fp and emb_res.fingerprint != frozen_fp:
            mismatch_detected = True
            continue
        used_fps.append(emb_res.fingerprint)
        t_rec = time.perf_counter()
        rows = vector_recall_sql(
            db, where_sql=where_sql, base_params=base_params, query_vec=emb_res.vectors[0],
            dim=emb_res.dimension, fingerprint=emb_res.fingerprint,
            group_kb_ids=[e[0].id for e in entries], limit=candidate_k,
        )
        recall_ms_total += round((time.perf_counter() - t_rec) * 1000, 2)
        if rows:
            vector_lists.append(rows)

    return _build_vector_outcome(
        vector_lists=vector_lists, used_models=used_models, used_fps=used_fps,
        first_source=first_source, mismatch_detected=mismatch_detected,
        vec_coverage_count=vec_coverage_count, embed_ms_total=embed_ms_total, recall_ms_total=recall_ms_total,
    )
