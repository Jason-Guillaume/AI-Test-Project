"""知识处理与索引流水线（解析 -> 分块 -> 指纹隔离增量向量化 -> PG 混合索引 -> 代际冻结）。"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.storage import resolve_artifact_path
from app.modules.execution.models import Artifact, Job
from app.modules.execution.service import ExecutionService
from app.modules.knowledge.chunk_persistence import (
    EmbeddingBatchResolution,
    activate_document_chunks,
    deactivate_document_chunks,
    purge_document_chunks,
    resolve_chunk_embeddings,
    write_document_chunks,
)
from app.modules.knowledge.chunking import ChunkingOutcome, compute_content_hash, run_chunking_pipeline
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.parsers import ParsedDocument, parse_document
from app.modules.knowledge.reader.projection import build_document_projection
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.knowledge.schemas import ChunkingConfig, RetrievalConfig

logger = logging.getLogger(__name__)

# 超过该字符数的文档默认走后台统一 RQ Job 异步索引
ASYNC_INDEX_CHAR_THRESHOLD = 20_000

__all__ = [
    "ASYNC_INDEX_CHAR_THRESHOLD",
    "activate_document_chunks",
    "deactivate_document_chunks",
    "index_document_pipeline",
    "purge_document_chunks",
]


def _load_configs(kb: KnowledgeBase | None) -> tuple[RetrievalConfig, ChunkingConfig]:
    rc = RetrievalConfig.model_validate(kb.retrieval_config_json) if (kb and kb.retrieval_config_json) else RetrievalConfig()
    cc = (
        ChunkingConfig.model_validate(kb.chunking_config_json)
        if (kb and kb.chunking_config_json)
        else ChunkingConfig(max_size=rc.chunk_size, overlap=rc.chunk_overlap)
    )
    return rc, cc


def _ensure_index_job(
    db: Session, *, doc: KnowledgeDocument, org_id: int, user_id: int | None, force_reembed: bool, job_id: int | None
) -> Job:
    job = db.get(Job, job_id) if job_id is not None else None
    if job is not None:
        return job
    return ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=doc.project_id,
        job_type="knowledge_index",
        user_id=user_id,
        payload={"document_id": doc.id, "version": doc.current_version, "force_reembed": force_reembed},
        is_idempotent=True,
        max_retries=2,
    )


def _parse_source_for_indexing(
    db: Session, *, doc: KnowledgeDocument, raw_bytes: bytes | None, filename: str | None, reparse_from_artifact: bool
) -> tuple[ParsedDocument, bytes | None, str]:
    bytes_to_parse = raw_bytes
    fname = filename or doc.source_ref
    if (reparse_from_artifact or bytes_to_parse is None) and doc.artifact_id and (reparse_from_artifact or doc.source_type in {"pdf", "docx", "xlsx"}):
        art = db.get(Artifact, doc.artifact_id)
        if art is not None:
            path = resolve_artifact_path(art.storage_path)
            if path.exists():
                bytes_to_parse = path.read_bytes()
                fname = art.name
    parsed = parse_document(
        raw_bytes=bytes_to_parse,
        raw_text=None if bytes_to_parse is not None else doc.content,
        filename=fname,
        source_type=doc.source_type,
    )
    if parsed.plain_text and (bytes_to_parse is not None or reparse_from_artifact):
        doc.content = parsed.plain_text
        doc.content_hash = compute_content_hash(parsed.plain_text)
    return parsed, bytes_to_parse, fname


def _sync_version_status(db: Session, doc: KnowledgeDocument, *, status: str, chunk_count: int | None = None) -> None:
    ver = db.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.document_id == doc.id,
            KnowledgeDocumentVersion.version_number == doc.current_version,
        )
    )
    if ver is not None:
        if chunk_count is not None:
            ver.chunk_count = chunk_count
        ver.index_status = status


def _mark_index_failed(db: Session, doc: KnowledgeDocument, job: Job | None, exc: Exception, *, stage_inactive: bool) -> None:
    err_msg = getattr(exc, "message", None) or str(exc)
    if not stage_inactive:
        doc.index_status = "failed"
        doc.index_error = err_msg[:1000]
        if doc.parse_status == "pending":
            doc.parse_status = "failed"
        elif doc.keyword_status == "pending":
            doc.keyword_status = "failed"
        else:
            doc.vector_status = "failed"
        doc.updated_at = datetime.now(UTC)
        _sync_version_status(db, doc, status="failed")
    if job is not None:
        ExecutionService.finish_job(db, job, status="failed", error_message=err_msg[:1000])
    db.flush()
    logger.error("知识文档索引失败 doc_id=%s stage_inactive=%s error=%s", doc.id, stage_inactive, err_msg)


def _finalize_document_index_state(
    db: Session,
    *,
    doc: KnowledgeDocument,
    kb: KnowledgeBase | None,
    chunk_outcome: ChunkingOutcome,
    emb_res: EmbeddingBatchResolution,
    vec_count: int,
    generation: int,
    stage_inactive: bool,
) -> str:
    total = len(chunk_outcome.drafts)
    vec_status = (
        "indexed"
        if (vec_count > 0 and vec_count == total)
        else ("skipped_unconfigured" if not emb_res.vector_available else "partial")
    )
    if stage_inactive:
        return vec_status
    now = datetime.now(UTC)
    doc.chunk_count = total
    doc.vector_chunk_count = vec_count
    doc.parse_status = "parsed"
    doc.keyword_status = "indexed"
    doc.vector_status = vec_status
    doc.parser_used = chunk_outcome.parser_used
    doc.chunker_used = chunk_outcome.chunker_used
    doc.index_generation = generation
    doc.embedding_fingerprint = emb_res.used_fingerprint
    doc.index_status = "indexed"
    doc.index_error = ""
    doc.indexed_at = now
    doc.updated_at = now
    if kb is not None and emb_res.used_fingerprint and not kb.active_embedding_fingerprint:
        kb.active_embedding_fingerprint = emb_res.used_fingerprint
        kb.active_embedding_dim = emb_res.used_dim
        kb.active_embedding_model = emb_res.used_model_name
        kb.active_embedding_model_id = emb_res.used_model_id
    _sync_version_status(db, doc, status="indexed", chunk_count=total)
    return vec_status


def _refresh_active_projection(
    db: Session, doc: KnowledgeDocument, parsed_blocks: list[Any], *, stage_inactive: bool
) -> tuple[str, bool]:
    """在非暂存索引模式下刷新文档活跃阅读投影并返回 (projection_revision, projection_changed)。"""
    if stage_inactive:
        return "", False
    prev_proj_rev = db.scalar(
        select(KnowledgeSection.projection_revision)
        .where(
            KnowledgeSection.document_id == doc.id,
            KnowledgeSection.document_version == doc.current_version,
            KnowledgeSection.is_active.is_(True),
        )
        .limit(1)
    )
    sections = build_document_projection(db, doc, parsed_blocks=parsed_blocks)
    proj_rev = sections[0].projection_revision if sections else ""
    return proj_rev, bool(proj_rev and proj_rev != (prev_proj_rev or ""))


def index_document_pipeline(
    db: Session, *, doc: KnowledgeDocument, org_id: int, user_id: int | None,
    raw_bytes: bytes | None = None, filename: str | None = None,
    reparse_from_artifact: bool = False, force_reembed: bool = False,
    job_id: int | None = None, target_generation: int | None = None,
    stage_inactive: bool = False, manage_job: bool = True,
) -> dict[str, Any]:
    """执行单篇文档完整解析、分块、指纹隔离增量向量化与 PG 混合索引落库。"""
    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None
    rc, cc = _load_configs(kb)
    generation = target_generation if target_generation is not None else (kb.active_index_generation if kb else 1)
    job = _ensure_index_job(db, doc=doc, org_id=org_id, user_id=user_id, force_reembed=force_reembed, job_id=job_id) if manage_job else None
    if not stage_inactive:
        if job is not None:
            doc.last_job_id = job.id
        doc.index_status, doc.parse_status, doc.keyword_status, doc.vector_status, doc.index_error = (
            "parsing", "pending", "pending", "pending", ""
        )
        db.flush()

    try:
        parsed, bytes_used, fname_used = _parse_source_for_indexing(
            db, doc=doc, raw_bytes=raw_bytes, filename=filename, reparse_from_artifact=reparse_from_artifact
        )
        if not stage_inactive:
            doc.parse_status, doc.index_status = "parsed", "indexing"
        if job is not None:
            job.progress = 30
        db.flush()

        chunk_outcome = run_chunking_pipeline(
            parsed=parsed, title=doc.title, raw_bytes=bytes_used, filename=fname_used,
            strategy=cc.strategy, unit=cc.unit, max_size=cc.max_size, overlap=cc.overlap,
            max_embedding_tokens=cc.max_embedding_tokens, tokenizer_name=cc.tokenizer_name,
            include_metadata_prefix=cc.include_metadata_prefix,
        )
        emb_res = resolve_chunk_embeddings(
            db, doc=doc, kb=kb, cfg=rc, org_id=org_id, drafts=chunk_outcome.drafts,
            force_reembed=force_reembed, stage_inactive=stage_inactive,
        )
        if job is not None:
            job.progress = 75
        db.flush()

        vec_count = write_document_chunks(
            db, doc=doc, drafts=chunk_outcome.drafts, resolved_vectors=emb_res.resolved_vectors,
            target_generation=generation, stage_inactive=stage_inactive,
        )
        vec_status = _finalize_document_index_state(
            db, doc=doc, kb=kb, chunk_outcome=chunk_outcome, emb_res=emb_res,
            vec_count=vec_count, generation=generation, stage_inactive=stage_inactive,
        )
        projection_revision, projection_changed = _refresh_active_projection(
            db, doc, parsed.blocks, stage_inactive=stage_inactive
        )
        if job is not None:
            ExecutionService.finish_job(db, job, status="succeeded")
        db.flush()
        return {
            "document_id": doc.id, "version": doc.current_version, "generation": generation,
            "chunk_count": len(chunk_outcome.drafts), "vector_chunk_count": vec_count,
            "reused_embeddings": emb_res.reused_count, "newly_embedded": emb_res.newly_embedded,
            "vector_available": emb_res.vector_available, "vector_status": vec_status,
            "parser_used": chunk_outcome.parser_used, "chunker_used": chunk_outcome.chunker_used,
            "embedding_fingerprint": emb_res.used_fingerprint, "embedding_dim": emb_res.used_dim,
            "embedding_model": emb_res.used_model_name, "embedding_model_id": emb_res.used_model_id,
            "degraded_reason": emb_res.degraded_reason or None,
            "projection_revision": projection_revision, "projection_changed": projection_changed,
            "job_id": job.id if job is not None else job_id, "status": "staged" if stage_inactive else "indexed",
        }
    except Exception as exc:  # noqa: BLE001
        _mark_index_failed(db, doc, job, exc, stage_inactive=stage_inactive)
        raise
