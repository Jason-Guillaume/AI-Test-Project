"""混合检索融合、重排序与 Citation 组装层。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.modules.knowledge.reranking import rerank_documents
from app.modules.knowledge.schemas import KnowledgeCitation, KnowledgeHitOut, RetrievalConfig


def fuse_rrf_candidates(
    *,
    vector_rows: list[dict[str, Any]],
    keyword_rows: list[dict[str, Any]],
    cfg: RetrievalConfig,
    use_vector: bool,
    use_keyword: bool,
) -> list[dict[str, Any]]:
    """使用 RRF（Reciprocal Rank Fusion）融合向量与关键词两路召回候选集。"""
    candidates: dict[int, dict[str, Any]] = {}
    rrf_k = cfg.rrf_k
    w_vec = cfg.vector_weight if use_vector else 0.0
    w_kw = cfg.keyword_weight if use_keyword else 0.0
    weight_sum = (w_vec + w_kw) or 1.0
    max_possible_rrf = weight_sum / (rrf_k + 1)

    for rank, row in enumerate(vector_rows, start=1):
        cid = int(row["chunk_id"])
        entry = candidates.setdefault(
            cid, {**row, "vector_score": 0.0, "keyword_score": 0.0, "rrf_raw": 0.0}
        )
        entry["vector_score"] = round(float(row["vec_score"]), 6)
        entry["rrf_raw"] += w_vec / (rrf_k + rank)

    for rank, row in enumerate(keyword_rows, start=1):
        cid = int(row["chunk_id"])
        entry = candidates.setdefault(
            cid, {**row, "vector_score": 0.0, "keyword_score": 0.0, "rrf_raw": 0.0}
        )
        entry["keyword_score"] = round(float(row["kw_score"]), 6)
        entry["rrf_raw"] += w_kw / (rrf_k + rank)

    fused = list(candidates.values())
    for item in fused:
        rrf_norm = item["rrf_raw"] / max_possible_rrf if max_possible_rrf > 0 else 0.0
        abs_signal = max(item["vector_score"], min(1.0, item["keyword_score"] * 2.0))
        item["recall_score"] = round(min(1.0, rrf_norm * 0.65 + abs_signal * 0.35), 6)
        item["final_score"] = item["recall_score"]
        item["rerank_score"] = None

    fused.sort(key=lambda x: (x["recall_score"], x["vector_score"], x["keyword_score"]), reverse=True)
    return fused


def apply_rerank(
    db: Session,
    *,
    org_id: int,
    query: str,
    fused: list[dict[str, Any]],
    rerank_model_id: int | None,
    rerank_top_n: int,
    strict_rerank: bool,
) -> tuple[list[dict[str, Any]], str | None]:
    """对头部候选集执行可选 Rerank 重排序。"""
    if not fused:
        return fused, None
    rerank_pool = fused[: min(rerank_top_n, len(fused))]
    rr_out = rerank_documents(
        db,
        organization_id=org_id,
        query=query,
        documents=[c["content"] for c in rerank_pool],
        model_config_id=rerank_model_id,
        top_n=len(rerank_pool),
        allow_fallback=not strict_rerank,
    )
    if rr_out.scores_by_index:
        for idx, item in enumerate(rerank_pool):
            if idx in rr_out.scores_by_index:
                item["rerank_score"] = round(float(rr_out.scores_by_index[idx]), 6)
                item["final_score"] = item["rerank_score"]
        rerank_pool.sort(key=lambda x: (x["final_score"], x["recall_score"]), reverse=True)
        fused = rerank_pool + fused[len(rerank_pool) :]
    return fused, rr_out.model_name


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
        if item["final_score"] < score_threshold:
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
