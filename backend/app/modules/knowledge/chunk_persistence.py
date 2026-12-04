"""知识切片向量解析、指纹隔离增量复用与 PostgreSQL 切片落库辅助模块。"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.modules.knowledge.chunking import ChunkDraft
from app.modules.knowledge.embedding import (
    embed_texts_with_record,
    resolve_effective_embedding_model,
)
from app.modules.knowledge.model_lookup import ModelConfigRecord, compute_embedding_fingerprint
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from app.modules.knowledge.schemas import RetrievalConfig


@dataclass(frozen=True)
class EmbeddingBatchResolution:
    """单篇文档切片增量向量化结果摘要。"""

    resolved_vectors: list[tuple[list[float], int, str, str] | None]
    reused_count: int
    newly_embedded: int
    vector_available: bool
    degraded_reason: str
    used_fingerprint: str
    used_dim: int | None
    used_model_name: str
    used_model_id: int | None


def load_cached_embeddings(db: Session, document_id: int) -> dict[tuple[str, str], tuple[list[float], int, str, str]]:
    """仅按 (content_hash, embedding_fingerprint) 双键缓存旧切片向量，杜绝跨模型误复用。"""
    cached: dict[tuple[str, str], tuple[list[float], int, str, str]] = {}
    old_chunks = db.scalars(
        select(KnowledgeChunk).where(
            KnowledgeChunk.document_id == document_id,
            KnowledgeChunk.embedding.is_not(None),
        )
    ).all()
    for oc in old_chunks:
        if oc.content_hash and oc.embedding is not None and oc.embedding_dim and oc.embedding_fingerprint:
            cached[(oc.content_hash, oc.embedding_fingerprint)] = (
                list(oc.embedding),
                int(oc.embedding_dim),
                oc.embedding_model,
                oc.embedding_fingerprint,
            )
    return cached


def _resolve_target_model_for_indexing(
    db: Session, *, org_id: int, kb: KnowledgeBase | None, stage_inactive: bool
) -> tuple[ModelConfigRecord | None, str]:
    if not stage_inactive and kb is not None and kb.active_embedding_model_id is not None and kb.active_embedding_fingerprint:
        try:
            return resolve_effective_embedding_model(
                db, organization_id=org_id, override_model_id=kb.active_embedding_model_id
            )
        except Exception:  # noqa: BLE001
            pass
    return resolve_effective_embedding_model(
        db, organization_id=org_id, kb_model_id=(kb.embedding_model_id if kb else None)
    )


def resolve_chunk_embeddings(
    db: Session,
    *,
    doc: KnowledgeDocument,
    kb: KnowledgeBase | None,
    cfg: RetrievalConfig,
    org_id: int,
    drafts: list[ChunkDraft],
    force_reembed: bool,
    stage_inactive: bool,
) -> EmbeddingBatchResolution:
    """对比 (content_hash, embedding_fingerprint) 复用未变切片向量，仅对新增或变更模型切片调推理接口。"""
    cached_vectors = {} if force_reembed else load_cached_embeddings(db, doc.id)
    emb_cfg, emb_src = _resolve_target_model_for_indexing(db, org_id=org_id, kb=kb, stage_inactive=stage_inactive)
    expected_fp = ""
    if emb_cfg is not None:
        known_dim = (kb.active_embedding_dim if kb and kb.active_embedding_dim else None) or (
            (emb_cfg.capability_probe_json or {}).get("dimension")
        )
        if known_dim:
            expected_fp = compute_embedding_fingerprint(emb_cfg, int(known_dim))

    resolved: list[tuple[list[float], int, str, str] | None] = [None] * len(drafts)
    to_embed_indices: list[int] = []
    to_embed_texts: list[str] = []
    reused_count = 0

    for idx, draft in enumerate(drafts):
        cached = cached_vectors.get((draft.content_hash, expected_fp)) if expected_fp else None
        if cached is not None:
            resolved[idx] = cached
            reused_count += 1
        else:
            to_embed_indices.append(idx)
            to_embed_texts.append(draft.content)

    vector_available = emb_cfg is not None
    degraded_reason = "" if emb_cfg is not None else "embedding_model_not_configured"
    newly_embedded = 0
    used_fp = expected_fp
    used_dim: int | None = kb.active_embedding_dim if kb else None
    used_model_name = emb_cfg.model_id if emb_cfg else ""
    used_model_id = emb_cfg.id if emb_cfg else None

    if to_embed_texts:
        emb_res = embed_texts_with_record(emb_cfg, to_embed_texts, source=emb_src, default_dim=cfg.embedding_dim)
        vector_available = emb_res.vector_available
        degraded_reason = emb_res.degraded_reason
        if emb_res.vector_available and emb_res.vectors:
            newly_embedded = len(to_embed_indices)
            used_fp = emb_res.fingerprint
            used_dim = emb_res.dimension
            used_model_name = emb_res.model_name
            used_model_id = emb_res.model_config_id
            for pos, draft_idx in enumerate(to_embed_indices):
                resolved[draft_idx] = (emb_res.vectors[pos], emb_res.dimension, emb_res.model_name, emb_res.fingerprint)

    return EmbeddingBatchResolution(
        resolved_vectors=resolved,
        reused_count=reused_count,
        newly_embedded=newly_embedded,
        vector_available=vector_available,
        degraded_reason=degraded_reason,
        used_fingerprint=used_fp,
        used_dim=used_dim,
        used_model_name=used_model_name,
        used_model_id=used_model_id,
    )


def write_document_chunks(
    db: Session,
    *,
    doc: KnowledgeDocument,
    drafts: list[ChunkDraft],
    resolved_vectors: list[tuple[list[float], int, str, str] | None],
    target_generation: int,
    stage_inactive: bool,
) -> int:
    """写入目标代际切片：普通入库覆盖同代际旧切片；代际重建仅清理同代际残留，不动旧活跃代际。"""
    db.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.document_id == doc.id,
            KnowledgeChunk.index_generation == target_generation,
        )
    )
    db.flush()

    vec_count = 0
    is_active = False if stage_inactive else (doc.deleted_at is None)
    for idx, draft in enumerate(drafts):
        vec_info = resolved_vectors[idx]
        emb_vec = vec_info[0] if vec_info else None
        emb_dim = vec_info[1] if vec_info else None
        emb_model = vec_info[2] if vec_info else ""
        emb_fp = vec_info[3] if vec_info else ""
        if emb_vec is not None:
            vec_count += 1
        db.add(
            KnowledgeChunk(
                document_id=doc.id,
                project_id=doc.project_id,
                knowledge_base_id=doc.knowledge_base_id,
                version_number=doc.current_version,
                index_generation=target_generation,
                chunk_index=draft.chunk_index,
                content=draft.content,
                content_hash=draft.content_hash,
                section_path=draft.section_path,
                page_number=draft.page_number,
                chunk_type=draft.chunk_type,
                token_count=draft.token_count,
                doc_item_refs=draft.doc_item_refs,
                search_tokens=draft.search_tokens,
                search_tsv=func.to_tsvector("simple", draft.search_tokens),
                embedding=emb_vec,
                embedding_dim=emb_dim,
                embedding_model=emb_model,
                embedding_fingerprint=emb_fp,
                is_active=is_active,
                metadata_json={
                    **(doc.metadata_json or {}),
                    **draft.metadata,
                    "category": doc.category,
                    "source_type": doc.source_type,
                    "source_ref": doc.source_ref,
                },
            )
        )
    return vec_count


def deactivate_document_chunks(db: Session, document_ids: list[int]) -> int:
    """软删除文档时同步停用对应切片，确保立刻移出混合检索范围。"""
    if not document_ids:
        return 0
    res = db.execute(update(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(document_ids)).values(is_active=False))
    return int(res.rowcount or 0)


def activate_document_chunks(db: Session, document_ids: list[int]) -> int:
    """从回收站恢复文档时同步重新激活当前代际切片。"""
    if not document_ids:
        return 0
    docs = list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(document_ids))).all())
    total = 0
    for d in docs:
        res = db.execute(
            update(KnowledgeChunk)
            .where(KnowledgeChunk.document_id == d.id, KnowledgeChunk.index_generation == d.index_generation)
            .values(is_active=True)
        )
        total += int(res.rowcount or 0)
    return total


def purge_document_chunks(db: Session, document_ids: list[int]) -> int:
    """物理删除文档前彻底清理全部代际切片索引。"""
    if not document_ids:
        return 0
    res = db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(document_ids)))
    return int(res.rowcount or 0)
