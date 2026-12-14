"""知识库 ORM 模型（4 张核心表：知识库、文档、文档版本、分块向量与全文索引）。

采用 PostgreSQL + pgvector（HNSW 多维度局部表达式索引）与 TSVECTOR（GIN 倒排索引）
+ pg_trgm（GIN 三元组模糊索引），并记录索引代际、Embedding 配置指纹与独立解析/关键词/向量状态。
"""
from __future__ import annotations

from datetime import UTC, datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    """返回当前 UTC 时间（带时区）。"""
    return datetime.now(UTC)


class KnowledgeBase(Base):
    """项目级知识库配置表（含模型绑定、冻结索引代际指纹、分块/检索策略与业务资产白名单）。"""

    __tablename__ = "knowledge_bases"
    __table_args__ = (
        Index("ix_knowledge_bases_project_category", "project_id", "category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(
        String(64), nullable=False, default="general"
    )  # general/requirement/business_doc/api_doc/test_case/business_flow/defect/test_standard/tech_doc
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 接入统一模型管理契约（model_configs）
    embedding_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    rerank_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    summary_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    summary_config_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # 冻结当前活跃索引代际与 Embedding 指纹，防止默认模型变更导致静默混用向量空间
    active_index_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    active_embedding_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    active_embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_embedding_model: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    active_embedding_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    rebuild_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rebuild_reason: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    # 分块与检索策略可配置参数
    chunking_config_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    retrieval_config_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # 经明确授权允许同步纳入检索的项目业务资产类型列表
    authorized_asset_types: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class KnowledgeDocument(Base):
    """知识库文档元数据、独立解析/关键词/向量覆盖状态与原文表（严格按项目隔离）。"""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        Index("ix_kdoc_project_kb_status", "project_id", "knowledge_base_id", "index_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    knowledge_base_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="general", index=True)
    source_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="markdown"
    )  # markdown/txt/pdf/docx/xlsx/csv/json/openapi/business_asset
    source_origin: Mapped[str] = mapped_column(
        String(64), nullable=False, default="manual"
    )  # upload/manual/import/business_sync
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    index_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", index=True
    )  # pending/parsing/indexing/indexed/failed/deleted
    # 独立跟踪解析、关键词倒排与语义向量覆盖状态
    parse_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    keyword_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    vector_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    parser_used: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    chunker_used: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    index_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    embedding_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    vector_chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    index_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class KnowledgeDocumentVersion(Base):
    """知识库文档历史版本表（记录每次内容变更快照与索引状态）。"""

    __tablename__ = "knowledge_document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number", name="uq_kdoc_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    content_snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="")
    artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True
    )
    change_note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    index_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class KnowledgeChunk(Base):
    """知识库文本分块与混合索引表（pgvector 向量 + PostgreSQL TSVECTOR + pg_trgm + 代际指纹）。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_kchunk_project_active", "project_id", "knowledge_base_id", "is_active"),
        Index(
            "ix_kchunk_project_gen_fp",
            "project_id",
            "knowledge_base_id",
            "index_generation",
            "embedding_fingerprint",
            "is_active",
        ),
        Index("ix_kchunk_search_tsv_gin", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    knowledge_base_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    index_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    section_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_type: Mapped[str] = mapped_column(String(32), nullable=False, default="text")  # text/table/code/endpoint
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    doc_item_refs: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # 中文分词词元序列与 PostgreSQL 倒排全文向量
    search_tokens: Mapped[str] = mapped_column(Text, nullable=False, default="")
    search_tsv: Mapped[str | None] = mapped_column(TSVECTOR, nullable=True)
    # pgvector 原生语义向量列（配合多维度局部 HNSW 索引与指纹隔离）
    embedding: Mapped[list[float] | None] = mapped_column(Vector(), nullable=True)
    embedding_dim: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    embedding_model: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    embedding_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


# 重导出知识中心增量表，确保 Alembic Base.metadata 自动发现且对外导入路径统一
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary  # noqa: E402, F401
