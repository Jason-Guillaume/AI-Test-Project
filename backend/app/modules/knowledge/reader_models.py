"""知识中心阅读投影与证据摘要 ORM 模型（2 张增量领域表）。

- `KnowledgeSection`：内容版本绑定的确定性章节阅读投影与规范化原文块（Unicode 码点坐标）。
- `KnowledgeSummary`：作用域不可变摘要修订，生成态与审核态严格正交，含输入清单哈希与乐观锁。
"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    """返回当前 UTC aware 时间。"""
    return datetime.now(UTC)


class KnowledgeSection(Base):
    """知识文档内容版本绑定的阅读章节投影表（严禁与重叠 RAG 切片混用）。"""

    __tablename__ = "knowledge_sections"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "document_version",
            "projection_revision",
            "section_key",
            name="uq_ksec_doc_ver_proj_key",
        ),
        Index(
            "ix_ksec_doc_ver_active_ord",
            "document_id",
            "document_version",
            "is_active",
            "parent_section_id",
            "ordinal",
        ),
        Index("ix_ksec_project_active", "project_id", "knowledge_base_id", "is_active"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    knowledge_base_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    document_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    document_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    projection_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_section_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_sections.id", ondelete="CASCADE"), nullable=True, index=True
    )
    section_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    heading_path: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_block_start: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_block_end: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    normalized_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    blocks_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source_content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    parser_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class KnowledgeSummary(Base):
    """知识中心不可变摘要修订表（支持章节/文档/主题/知识库四级作用域与独立审核流）。"""

    __tablename__ = "knowledge_summaries"
    __table_args__ = (
        UniqueConstraint("project_id", "scope_type", "scope_key", "revision_number", name="uq_ksum_scope_rev"),
        Index("ix_ksum_project_scope_current", "project_id", "scope_type", "scope_key", "is_current"),
        Index(
            "ix_ksum_project_kb_status",
            "project_id",
            "knowledge_base_id",
            "generation_status",
            "review_status",
        ),
        Index("ix_ksum_doc_ver_current", "document_id", "document_version", "is_current"),
        Index(
            "uq_ksum_one_current_per_scope",
            "project_id",
            "scope_type",
            "scope_key",
            unique=True,
            postgresql_where=text("is_current IS TRUE"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    knowledge_base_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scope_type: Mapped[str] = mapped_column(String(24), nullable=False)  # section/document/topic/base
    scope_key: Mapped[str] = mapped_column(String(200), nullable=False)
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=True, index=True
    )
    document_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_sections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    projection_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    supersedes_summary_id: Mapped[int | None] = mapped_column(
        ForeignKey("knowledge_summaries.id", ondelete="SET NULL"), nullable=True
    )
    input_manifest_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    source_manifest_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False, default="kc-summary-v1")
    output_schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    model_config_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    model_fingerprint: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    idempotency_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False, default="", index=True)
    generation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="not_generated")
    stale_reason: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    failure_category: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    failure_message: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    coverage_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    coverage_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    review_status: Mapped[str] = mapped_column(String(24), nullable=False, default="not_reviewed")
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unverified", index=True)
    reviewed_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_comment: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    review_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    usage_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
