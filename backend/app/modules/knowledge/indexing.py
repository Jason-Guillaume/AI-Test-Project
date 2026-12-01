"""知识处理与索引流水线（解析 -> 清洗 -> 分块 -> 增量向量化 -> PG 向量/全文索引 -> 统一 Job）。

特性：
- 增量更新：对比同文档旧版本切片的 `content_hash` 与 `embedding_model`，未变化切片直接复用已有向量，避免重复调用 Embedding 模型；
- 失败恢复：解析或向量化异常时准确记录 `index_status='failed'` 与 `index_error`，支持后续重试；
- 删除同步清理：软删除时立即将 `knowledge_chunks.is_active=False`，物理删除时级联清空；
- 大文档后台任务：复用统一 `ExecutionService.create_job(job_type='knowledge_index')`，不另建第二套调度器。
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.execution.models import Artifact
from app.modules.execution.service import ExecutionService
from app.modules.knowledge.chunking import chunk_parsed_document, compute_content_hash
from app.modules.knowledge.embedding import embed_texts
from app.modules.knowledge.models import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
)
from app.modules.knowledge.parsers import parse_document
from app.modules.knowledge.schemas import RetrievalConfig

logger = logging.getLogger(__name__)

# 超过该字符数的文档默认走后台统一 Job 异步索引
ASYNC_INDEX_CHAR_THRESHOLD = 20_000


def _load_retrieval_config(kb: KnowledgeBase | None) -> RetrievalConfig:
    if kb is None or not kb.retrieval_config_json:
        return RetrievalConfig()
    return RetrievalConfig.model_validate(kb.retrieval_config_json)


def index_document_pipeline(
    db: Session,
    *,
    doc: KnowledgeDocument,
    org_id: int,
    user_id: int | None,
    raw_bytes: bytes | None = None,
    filename: str | None = None,
    reparse_from_artifact: bool = False,
    force_reembed: bool = False,
    job_id: int | None = None,
) -> dict[str, Any]:
    """执行单篇文档的完整解析、结构分块、增量 Embedding 与 PostgreSQL 混合索引落库。"""
    kb = db.get(KnowledgeBase, doc.knowledge_base_id) if doc.knowledge_base_id else None
    cfg = _load_retrieval_config(kb)

    # 统一任务执行协议：若外部未传入 job_id，则自动创建并跟踪 knowledge_index 任务
    job = None
    if job_id is not None:
        from app.modules.execution.models import Job

        job = db.get(Job, job_id)
    if job is None:
        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=doc.project_id,
            job_type="knowledge_index",
            user_id=user_id,
            payload={
                "document_id": doc.id,
                "version": doc.current_version,
                "force_reembed": force_reembed,
            },
            is_idempotent=True,
            max_retries=2,
        )
    doc.last_job_id = job.id
    doc.index_status = "parsing"
    doc.index_error = ""
    db.flush()

    try:
        # 1. 文档解析（支持从原始上传文件重新解析，或基于正文解析）
        bytes_to_parse = raw_bytes
        fname = filename or doc.source_ref
        if reparse_from_artifact and bytes_to_parse is None and doc.artifact_id:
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

        doc.index_status = "indexing"
        job.progress = 30
        db.flush()

        # 2. 结构感知分块
        drafts = chunk_parsed_document(
            parsed,
            title=doc.title,
            chunk_size=cfg.chunk_size,
            chunk_overlap=cfg.chunk_overlap,
        )

        # 3. 增量更新优化：收集该文档已有切片的 (content_hash -> embedding) 缓存
        cached_vectors: dict[str, tuple[list[float], int, str]] = {}
        if not force_reembed:
            old_chunks = db.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.document_id == doc.id,
                    KnowledgeChunk.embedding.is_not(None),
                )
            ).all()
            for oc in old_chunks:
                if oc.content_hash and oc.embedding is not None and oc.embedding_dim:
                    cached_vectors[oc.content_hash] = (list(oc.embedding), int(oc.embedding_dim), oc.embedding_model)

        # 仅对新增或变更的切片调用 Embedding 服务
        to_embed_indices: list[int] = []
        to_embed_texts: list[str] = []
        reused_count = 0
        resolved_vectors: list[tuple[list[float], int, str] | None] = [None] * len(drafts)

        # 如果切换了 Embedding 模型，不复用旧模型向量
        target_model_id = kb.embedding_model_id if kb else None
        target_model_tag = ""
        if target_model_id is not None:
            from app.modules.agents.models import ModelConfig

            mc = db.get(ModelConfig, target_model_id)
            target_model_tag = mc.model_id if mc else ""

        for idx, d in enumerate(drafts):
            cached = cached_vectors.get(d.content_hash)
            if cached is not None and (not target_model_tag or cached[2] == target_model_tag):
                resolved_vectors[idx] = cached
                reused_count += 1
            else:
                to_embed_indices.append(idx)
                to_embed_texts.append(d.content)

        if to_embed_texts:
            emb_res = embed_texts(
                db,
                organization_id=org_id,
                texts=to_embed_texts,
                model_config_id=target_model_id,
                default_dim=cfg.embedding_dim,
            )
            for pos, draft_idx in enumerate(to_embed_indices):
                resolved_vectors[draft_idx] = (
                    emb_res.vectors[pos],
                    emb_res.dimension,
                    emb_res.model_name,
                )

        job.progress = 75
        db.flush()

        # 4. 原子替换该文档的切片，同时写入 pgvector 与 PostgreSQL TSVECTOR
        db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
        db.flush()

        for idx, d in enumerate(drafts):
            vec_info = resolved_vectors[idx]
            emb_vec = vec_info[0] if vec_info else None
            emb_dim = vec_info[1] if vec_info else None
            emb_model = vec_info[2] if vec_info else ""
            chunk = KnowledgeChunk(
                document_id=doc.id,
                project_id=doc.project_id,
                knowledge_base_id=doc.knowledge_base_id,
                version_number=doc.current_version,
                chunk_index=d.chunk_index,
                content=d.content,
                content_hash=d.content_hash,
                section_path=d.section_path,
                page_number=d.page_number,
                chunk_type=d.chunk_type,
                token_count=d.token_count,
                search_tokens=d.search_tokens,
                search_tsv=func.to_tsvector("simple", d.search_tokens),
                embedding=emb_vec,
                embedding_dim=emb_dim,
                embedding_model=emb_model,
                is_active=doc.deleted_at is None,
                metadata_json={
                    **(doc.metadata_json or {}),
                    **d.metadata,
                    "category": doc.category,
                    "source_type": doc.source_type,
                    "source_ref": doc.source_ref,
                },
            )
            db.add(chunk)

        now = datetime.now(UTC)
        doc.chunk_count = len(drafts)
        doc.index_status = "indexed"
        doc.index_error = ""
        doc.indexed_at = now
        doc.updated_at = now

        # 同步更新当前版本记录的索引状态
        ver = db.scalar(
            select(KnowledgeDocumentVersion).where(
                KnowledgeDocumentVersion.document_id == doc.id,
                KnowledgeDocumentVersion.version_number == doc.current_version,
            )
        )
        if ver is not None:
            ver.chunk_count = len(drafts)
            ver.index_status = "indexed"

        ExecutionService.finish_job(db, job, status="succeeded")
        db.flush()
        logger.info(
            "知识文档索引完成 doc_id=%s version=%s chunks=%s reused_embeddings=%s newly_embedded=%s",
            doc.id,
            doc.current_version,
            len(drafts),
            reused_count,
            len(to_embed_texts),
        )
        return {
            "document_id": doc.id,
            "version": doc.current_version,
            "chunk_count": len(drafts),
            "reused_embeddings": reused_count,
            "newly_embedded": len(to_embed_texts),
            "job_id": job.id,
            "status": "indexed",
        }
    except Exception as exc:  # noqa: BLE001
        err_msg = getattr(exc, "message", None) or str(exc)
        doc.index_status = "failed"
        doc.index_error = err_msg[:1000]
        doc.updated_at = datetime.now(UTC)
        ver = db.scalar(
            select(KnowledgeDocumentVersion).where(
                KnowledgeDocumentVersion.document_id == doc.id,
                KnowledgeDocumentVersion.version_number == doc.current_version,
            )
        )
        if ver is not None:
            ver.index_status = "failed"
        ExecutionService.finish_job(db, job, status="failed", error_message=err_msg[:1000])
        db.flush()
        logger.error("知识文档索引失败 doc_id=%s error=%s", doc.id, err_msg)
        raise


def run_background_index_job(
    *,
    document_id: int,
    org_id: int,
    user_id: int | None,
    job_id: int,
    reparse_from_artifact: bool = False,
    force_reembed: bool = False,
) -> None:
    """FastAPI BackgroundTasks 回调：在独立数据库会话中执行大文档索引并提交状态。"""
    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, document_id)
        if doc is None:
            return
        try:
            index_document_pipeline(
                db,
                doc=doc,
                org_id=org_id,
                user_id=user_id,
                reparse_from_artifact=reparse_from_artifact,
                force_reembed=force_reembed,
                job_id=job_id,
            )
            db.commit()
        except Exception:  # noqa: BLE001
            # 失败状态已在 index_document_pipeline 中写入 doc 与 job，需要持久化提交
            db.commit()


def deactivate_document_chunks(db: Session, document_ids: list[int]) -> int:
    """软删除文档时同步停用对应切片，确保立刻移出混合检索范围。"""
    if not document_ids:
        return 0
    res = db.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.document_id.in_(document_ids))
        .values(is_active=False)
    )
    return int(res.rowcount or 0)


def activate_document_chunks(db: Session, document_ids: list[int]) -> int:
    """从回收站恢复文档时同步重新激活已有切片。"""
    if not document_ids:
        return 0
    res = db.execute(
        update(KnowledgeChunk)
        .where(KnowledgeChunk.document_id.in_(document_ids))
        .values(is_active=True)
    )
    return int(res.rowcount or 0)


def purge_document_chunks(db: Session, document_ids: list[int]) -> int:
    """物理删除文档前彻底清理全部切片索引。"""
    if not document_ids:
        return 0
    res = db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id.in_(document_ids)))
    return int(res.rowcount or 0)
