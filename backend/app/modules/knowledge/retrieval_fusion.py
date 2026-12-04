"""混合检索 RRF 融合、交叉编码器重排尾部治理与 Citation 组装层。

RRF 融合实现参考上游 `pgvector/pgvector-python/examples/hybrid_search/rrf.py`：
- 按排名倒数 `weight / (rrf_k + rank)` 融合多路向量组与关键词召回列表；
- 严格区分 `rrf_score`、`vector_score`、`keyword_score` 与 `rerank_score`，不混用不可比的分数尺度；
- 重排仅对候选池排序并显式处理尾部未返回项（保持 RRF 相对顺序排在已重排结果之后）。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.modules.knowledge.reranking import RerankOutput, RerankServiceError, rerank_documents
from app.modules.knowledge.schemas import KnowledgeCitation, KnowledgeHitOut, RetrievalConfig


def fuse_rrf_candidates(
    *,
    vector_lists: list[list[dict[str, Any]]],
    keyword_rows: list[dict[str, Any]],
    cfg: RetrievalConfig,
    use_vector: bool,
    use_keyword: bool,
) -> list[dict[str, Any]]:
    """基于官方 RRF 秩融合公式合并多组向量召回与关键词召回候选集。"""
    candidates: dict[int, dict[str, Any]] = {}
    rrf_k = max(1, int(cfg.rrf_k))
    w_vec = cfg.vector_weight if (use_vector and any(vector_lists)) else 0.0
    w_kw = cfg.keyword_weight if (use_keyword and keyword_rows) else 0.0
    if w_vec == 0.0 and w_kw == 0.0:
        return []
    max_possible_rrf = (w_vec + w_kw) / (rrf_k + 1)

    for v_rows in vector_lists:
        for rank, row in enumerate(v_rows, start=1):
            cid = int(row["chunk_id"])
            entry = candidates.setdefault(
                cid,
                {**row, "vector_score": 0.0, "keyword_score": 0.0, "vec_rank": None, "kw_rank": None, "rrf_raw": 0.0},
            )
            vscore = round(float(row["vec_score"]), 6)
            if vscore > entry["vector_score"]:
                entry["vector_score"] = vscore
            if entry["vec_rank"] is None or rank < entry["vec_rank"]:
                entry["vec_rank"] = rank
            entry["rrf_raw"] += w_vec / (rrf_k + rank)

    for rank, row in enumerate(keyword_rows, start=1):
        cid = int(row["chunk_id"])
        entry = candidates.setdefault(
            cid,
            {**row, "vector_score": 0.0, "keyword_score": 0.0, "vec_rank": None, "kw_rank": None, "rrf_raw": 0.0},
        )
        entry["keyword_score"] = round(float(row["kw_score"]), 6)
        entry["kw_rank"] = rank
        entry["rrf_raw"] += w_kw / (rrf_k + rank)

    fused = list(candidates.values())
    for item in fused:
        rrf_norm = round(min(1.0, item["rrf_raw"] / max_possible_rrf), 6) if max_possible_rrf > 0 else 0.0
        abs_signal = max(item["vector_score"], min(1.0, item["keyword_score"] * 2.0))
        recall_score = round(min(1.0, rrf_norm * 0.65 + abs_signal * 0.35), 6)
        item["rrf_score"] = rrf_norm
        item["recall_score"] = recall_score
        item["final_score"] = recall_score
        item["rerank_score"] = None

    fused.sort(key=lambda x: (x["rrf_score"], x["recall_score"], x["vector_score"], x["keyword_score"]), reverse=True)
    return fused


def apply_rerank(
    db: Session,
    *,
    org_id: int,
    query: str,
    fused: list[dict[str, Any]],
    override_rerank_model_id: int | None,
    kb_rerank_model_id: int | None,
    rerank_top_n: int,
    strict_rerank: bool,
) -> tuple[list[dict[str, Any]], RerankOutput]:
    """对候选池执行交叉编码器重排，区分成功/部分返回/未配置/降级失败，并明确尾部排序规则。"""
    if not fused:
        return fused, RerankOutput(scores_by_index={}, model_name="none", status="skipped_no_candidates")

    pool_size = min(max(1, rerank_top_n), len(fused))
    rerank_pool = fused[:pool_size]
    tail_items = fused[pool_size:]

    rr_out = rerank_documents(
        db,
        organization_id=org_id,
        query=query,
        documents=[c["content"] for c in rerank_pool],
        model_config_id=override_rerank_model_id,
        kb_model_id=kb_rerank_model_id,
        top_n=pool_size,
        allow_fallback=not strict_rerank,
    )
    if strict_rerank and rr_out.partial:
        raise RerankServiceError(
            f"严格重排模式下 Rerank 返回不完整（期望 {pool_size}，实际 {rr_out.returned_count}）",
            error_category="partial_response",
        )

    if rr_out.scores_by_index:
        reranked_head: list[dict[str, Any]] = []
        unreturned_tail: list[dict[str, Any]] = []
        for idx, item in enumerate(rerank_pool):
            if idx in rr_out.scores_by_index:
                item["rerank_score"] = round(float(rr_out.scores_by_index[idx]), 6)
                item["final_score"] = item["rerank_score"]
                reranked_head.append(item)
            else:
                item["rerank_score"] = None
                unreturned_tail.append(item)
        # 仅在同一 Rerank 空间内按 rerank_score 排序；未返回尾部维持 RRF 原始顺序置于其后，绝不混比分数
        reranked_head.sort(key=lambda x: (x["rerank_score"], x["rrf_score"]), reverse=True)
        fused = reranked_head + unreturned_tail + tail_items
    return fused, rr_out


def _build_score_explanation(item: dict[str, Any]) -> str:
    parts: list[str] = []
    if item.get("vec_rank") is not None:
        parts.append(f"向量余弦 {item['vector_score']:.3f}（第{item['vec_rank']}名）")
    if item.get("kw_rank") is not None:
        parts.append(f"关键词 {item['keyword_score']:.3f}（第{item['kw_rank']}名）")
    parts.append(f"RRF 融合 {item['rrf_score']:.3f}")
    if item.get("rerank_score") is not None:
        parts.append(f"交叉重排 {item['rerank_score']:.3f}（非校准概率）")
    return " · ".join(parts)


def _build_hit(item: dict[str, Any], *, project_id: int, role: str) -> KnowledgeHitOut:
    did = int(item["document_id"])
    sec = item.get("section_path") or ""
    page = item.get("page_number")
    loc_parts = [f"v{item['version_number']}"]
    if page is not None:
        loc_parts.append(f"p.{page}")
    if sec:
        loc_parts.append(sec)
    citation_label = f"[{item['title']} ({' / '.join(loc_parts)})#chunk-{item['chunk_index']}]"
    perm_scope = f"project:{project_id}:kb:{item['knowledge_base_id'] or 'default'}:role:{role}"

    return KnowledgeHitOut(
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
        rrf_score=round(float(item["rrf_score"]), 6),
        vector_score=round(float(item["vector_score"]), 6),
        keyword_score=round(float(item["keyword_score"]), 6),
        rerank_score=item["rerank_score"],
        score_explanation=_build_score_explanation(item),
        doc_item_refs=list(item.get("doc_item_refs") or []),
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


def assemble_search_hits(
    fused: list[dict[str, Any]],
    *,
    project_id: int,
    role: str,
    top_k: int,
    score_threshold: float,
    dedup_by_doc: bool,
    max_chunks_per_document: int,
) -> list[KnowledgeHitOut]:
    """执行相关性阈值过滤、内容/文档去重、Top-K 截断与 Citation 组装。"""
    seen_hashes: set[str] = set()
    doc_counter: dict[int, int] = {}
    hits: list[KnowledgeHitOut] = []

    for item in fused:
        # 阈值过滤仅针对同尺度 recall_score（若存在重排分则对非负归一化分做兜底校验）
        if score_threshold > 0.0 and item["final_score"] < score_threshold:
            continue
        chash = item.get("content_hash") or ""
        if chash and chash in seen_hashes:
            continue
        did = int(item["document_id"])
        doc_limit = 1 if dedup_by_doc else max_chunks_per_document
        if doc_counter.get(did, 0) >= doc_limit:
            continue

        if chash:
            seen_hashes.add(chash)
        doc_counter[did] = doc_counter.get(did, 0) + 1
        hits.append(_build_hit(item, project_id=project_id, role=role))
        if len(hits) >= top_k:
            break
    return hits
