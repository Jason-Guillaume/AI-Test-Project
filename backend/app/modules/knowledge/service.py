"""知识库与混合检索统一业务门面（Facade）。

职责划分：
- 知识库/文档/版本/回收站/业务资产同步 -> `documents.py`
- 多格式解析 -> `parsers.py`
- 清洗与结构分块 -> `chunking.py`
- Embedding 适配 -> `embedding.py`
- Rerank 适配 -> `reranking.py`
- 索引流水线与统一 Job -> `indexing.py`
- pgvector + PG 全文/三元组 RRF 混合检索 -> `retrieval.py`
"""
from __future__ import annotations

from typing import Any

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.knowledge import documents as doc_ops
from app.modules.knowledge.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentVersion
from app.modules.knowledge.retrieval import hybrid_search
from app.modules.knowledge.schemas import (
    AgentKnowledgeSearchResponse,
    BusinessAssetSyncOut,
    BusinessAssetSyncRequest,
    ChunkPreviewRequest,
    ChunkPreviewResponse,
    KnowledgeBaseCreate,
    KnowledgeBaseHealthOut,
    KnowledgeBaseUpdate,
    KnowledgeDocCreate,
    KnowledgeDocUpdate,
    KnowledgeModelOptionOut,
    KnowledgeSearchRequest,
    RebuildPreviewOut,
    RebuildRequest,
    RebuildStartOut,
)


class KnowledgeService:
    """知识库管理与混合检索统一服务入口（兼容既有 V2 调用并暴露完整 RAG 能力）。"""

    # ─── 知识库管理 ────────────────────────────────────────────────────────────

    @staticmethod
    def list_knowledge_bases(
        db: Session, auth: AuthContext, project_id: int, *, category: str | None = None
    ) -> list[KnowledgeBase]:
        return doc_ops.list_knowledge_bases(db, auth, project_id, category=category)

    @staticmethod
    def create_knowledge_base(
        db: Session, auth: AuthContext, project_id: int, body: KnowledgeBaseCreate
    ) -> KnowledgeBase:
        return doc_ops.create_knowledge_base(db, auth, project_id, body)

    @staticmethod
    def update_knowledge_base(
        db: Session, auth: AuthContext, project_id: int, kb_id: int, body: KnowledgeBaseUpdate
    ) -> KnowledgeBase:
        return doc_ops.update_knowledge_base(db, auth, project_id, kb_id, body)

    @staticmethod
    def get_kb_health(db: Session, auth: AuthContext, project_id: int, kb_id: int) -> KnowledgeBaseHealthOut:
        return doc_ops.get_kb_health(db, auth, project_id, kb_id)

    @staticmethod
    def list_project_knowledge_models(
        db: Session, auth: AuthContext, project_id: int, *, model_kind: str | None = None
    ) -> list[KnowledgeModelOptionOut]:
        return doc_ops.list_project_knowledge_models(db, auth, project_id, model_kind=model_kind)

    @staticmethod
    def test_project_knowledge_model(
        db: Session, auth: AuthContext, project_id: int, model_id: int
    ) -> dict[str, Any]:
        return doc_ops.test_project_knowledge_model(db, auth, project_id, model_id)

    @staticmethod
    def preview_kb_chunking(
        db: Session, auth: AuthContext, project_id: int, kb_id: int, body: ChunkPreviewRequest
    ) -> ChunkPreviewResponse:
        return doc_ops.preview_kb_chunking(db, auth, project_id, kb_id, body)

    @staticmethod
    def preview_kb_rebuild(db: Session, auth: AuthContext, project_id: int, kb_id: int) -> RebuildPreviewOut:
        return doc_ops.preview_kb_rebuild(db, auth, project_id, kb_id)

    @staticmethod
    def start_kb_rebuild(
        db: Session, auth: AuthContext, project_id: int, kb_id: int, body: RebuildRequest
    ) -> RebuildStartOut:
        return doc_ops.start_kb_rebuild(db, auth, project_id, kb_id, body)

    @staticmethod
    def list_document_chunks(
        db: Session, auth: AuthContext, project_id: int, document_id: int, *, include_inactive: bool = False
    ) -> list[KnowledgeChunk]:
        return doc_ops.list_document_chunks(db, auth, project_id, document_id, include_inactive=include_inactive)

    # ─── 文档与版本管理 ────────────────────────────────────────────────────────

    @staticmethod
    def list_documents(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        knowledge_base_id: int | None = None,
        category: str | None = None,
        source_type: str | None = None,
        index_status: str | None = None,
        include_deleted: bool = False,
    ) -> list[KnowledgeDocument]:
        return doc_ops.list_documents(
            db,
            auth,
            project_id,
            knowledge_base_id=knowledge_base_id,
            category=category,
            source_type=source_type,
            index_status=index_status,
            include_deleted=include_deleted,
        )

    @staticmethod
    def create_document(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        title: str,
        content: str,
        source_type: str = "markdown",
        metadata: dict[str, Any] | None = None,
        category: str = "general",
        source_origin: str = "manual",
        source_ref: str = "",
        knowledge_base_id: int | None = None,
        change_note: str = "初始创建",
        async_index: bool = False,
        background_tasks: BackgroundTasks | None = None,
    ) -> KnowledgeDocument:
        body = KnowledgeDocCreate(
            title=title,
            content=content,
            source_type=source_type,
            category=category,
            source_origin=source_origin,
            source_ref=source_ref,
            knowledge_base_id=knowledge_base_id,
            metadata=metadata or {},
            change_note=change_note,
            async_index=async_index,
        )
        return doc_ops.create_document(db, auth, project_id, body, background_tasks=background_tasks)

    @staticmethod
    def upload_document(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        filename: str,
        file_bytes: bytes,
        content_type: str = "application/octet-stream",
        title: str | None = None,
        knowledge_base_id: int | None = None,
        category: str = "general",
        source_type: str | None = None,
        async_index: bool = False,
        background_tasks: BackgroundTasks | None = None,
    ) -> KnowledgeDocument:
        return doc_ops.upload_document(
            db,
            auth,
            project_id,
            filename=filename,
            file_bytes=file_bytes,
            content_type=content_type,
            title=title,
            knowledge_base_id=knowledge_base_id,
            category=category,
            source_type=source_type,
            async_index=async_index,
            background_tasks=background_tasks,
        )

    @staticmethod
    def update_document(
        db: Session,
        auth: AuthContext,
        project_id: int,
        document_id: int,
        body: KnowledgeDocUpdate,
        *,
        background_tasks: BackgroundTasks | None = None,
    ) -> KnowledgeDocument:
        return doc_ops.update_document(
            db, auth, project_id, document_id, body, background_tasks=background_tasks
        )

    @staticmethod
    def list_document_versions(
        db: Session, auth: AuthContext, project_id: int, document_id: int
    ) -> list[KnowledgeDocumentVersion]:
        return doc_ops.list_document_versions(db, auth, project_id, document_id)

    @staticmethod
    def reparse_document(
        db: Session,
        auth: AuthContext,
        project_id: int,
        document_id: int,
        *,
        async_index: bool = False,
        background_tasks: BackgroundTasks | None = None,
    ) -> KnowledgeDocument:
        return doc_ops.reparse_or_reindex_document(
            db,
            auth,
            project_id,
            document_id,
            reparse_from_artifact=True,
            force_reembed=False,
            async_index=async_index,
            background_tasks=background_tasks,
        )

    @staticmethod
    def reindex_document(
        db: Session,
        auth: AuthContext,
        project_id: int,
        document_id: int,
        *,
        force_reembed: bool = True,
        async_index: bool = False,
        background_tasks: BackgroundTasks | None = None,
    ) -> KnowledgeDocument:
        return doc_ops.reparse_or_reindex_document(
            db,
            auth,
            project_id,
            document_id,
            reparse_from_artifact=False,
            force_reembed=force_reembed,
            async_index=async_index,
            background_tasks=background_tasks,
        )

    @staticmethod
    def retry_failed_documents(
        db: Session, auth: AuthContext, project_id: int, *, knowledge_base_id: int | None = None
    ) -> dict[str, Any]:
        return doc_ops.retry_failed_documents(db, auth, project_id, knowledge_base_id=knowledge_base_id)

    @staticmethod
    def batch_delete_documents(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        document_ids: list[int],
        knowledge_base_id: int | None = None,
        hard_delete: bool = False,
    ) -> dict[str, Any]:
        return doc_ops.batch_delete_documents(
            db,
            auth,
            project_id,
            document_ids=document_ids,
            knowledge_base_id=knowledge_base_id,
            hard_delete=hard_delete,
        )

    @staticmethod
    def restore_documents(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        document_ids: list[int],
        knowledge_base_id: int | None = None,
    ) -> dict[str, Any]:
        return doc_ops.restore_documents(
            db, auth, project_id, document_ids=document_ids, knowledge_base_id=knowledge_base_id
        )

    @staticmethod
    def sync_business_assets(
        db: Session, auth: AuthContext, project_id: int, body: BusinessAssetSyncRequest
    ) -> BusinessAssetSyncOut:
        return doc_ops.sync_business_assets(db, auth, project_id, body)

    # ─── 混合检索与 Agent 检索接口 ─────────────────────────────────────────────

    @staticmethod
    def agent_search(
        db: Session,
        auth: AuthContext,
        project_id: int,
        req: KnowledgeSearchRequest,
        *,
        strict_rerank: bool = False,
    ) -> AgentKnowledgeSearchResponse:
        """面向 Agent Runtime 与高级检索的统一混合搜索接口。"""
        return hybrid_search(db, auth, project_id, req, strict_rerank=strict_rerank)

    @staticmethod
    def search(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        query: str,
        top_k: int = 5,
        knowledge_base_id: int | None = None,
        categories: list[str] | None = None,
        source_types: list[str] | None = None,
        rerank: bool | None = None,
    ) -> list[dict[str, Any]]:
        """兼容既有 `GET /knowledge/search` 返回列表形态，底层使用 pgvector + 全文混合检索。"""
        resp = hybrid_search(
            db,
            auth,
            project_id,
            KnowledgeSearchRequest(
                query=query,
                top_k=top_k,
                knowledge_base_id=knowledge_base_id,
                categories=categories,
                source_types=source_types,
                rerank=rerank,
            ),
        )
        return [h.model_dump(mode="json") for h in resp.hits]
