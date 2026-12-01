"""知识库 pgvector 向量索引、中文全文索引与版本/知识库生命周期表

Revision ID: 0004_knowledge_pgvector_hybrid
Revises: 0003_p4_p5_ai
Create Date: 2026-12-01 13:30:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_knowledge_pgvector_hybrid"
down_revision: Union[str, Sequence[str], None] = "0004_test_mgmt_domain"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 常见 Embedding 模型输出维度：采用 partial expression HNSW 索引兼顾多模型维度与 ANN 性能
HNSW_DIMENSIONS = (256, 384, 768, 1024, 1536)


def upgrade() -> None:
    """启用 pgvector / pg_trgm 扩展，创建知识库与版本表，升级文档与分块向量/全文索引。"""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")

    # 1. 创建项目级知识库表
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("embedding_model_id", sa.Integer(), nullable=True),
        sa.Column("rerank_model_id", sa.Integer(), nullable=True),
        sa.Column(
            "retrieval_config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "authorized_asset_types",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["embedding_model_id"], ["model_configs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rerank_model_id"], ["model_configs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_knowledge_bases_project_id", "knowledge_bases", ["project_id"], unique=False)
    op.create_index("ix_knowledge_bases_deleted_at", "knowledge_bases", ["deleted_at"], unique=False)
    op.create_index(
        "ix_knowledge_bases_project_category",
        "knowledge_bases",
        ["project_id", "category"],
        unique=False,
    )

    # 2. 升级 knowledge_documents 表
    op.add_column("knowledge_documents", sa.Column("knowledge_base_id", sa.Integer(), nullable=True))
    op.add_column(
        "knowledge_documents",
        sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("source_origin", sa.String(length=64), nullable=False, server_default="manual"),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("source_ref", sa.String(length=255), nullable=False, server_default=""),
    )
    op.add_column("knowledge_documents", sa.Column("artifact_id", sa.Integer(), nullable=True))
    op.add_column(
        "knowledge_documents",
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("current_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("index_status", sa.String(length=24), nullable=False, server_default="pending"),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("index_error", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column("knowledge_documents", sa.Column("last_job_id", sa.Integer(), nullable=True))
    op.add_column("knowledge_documents", sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("knowledge_documents", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "knowledge_documents",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_foreign_key(
        "fk_kdoc_knowledge_base_id",
        "knowledge_documents",
        "knowledge_bases",
        ["knowledge_base_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_kdoc_artifact_id",
        "knowledge_documents",
        "artifacts",
        ["artifact_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_kdoc_last_job_id",
        "knowledge_documents",
        "jobs",
        ["last_job_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_knowledge_documents_knowledge_base_id", "knowledge_documents", ["knowledge_base_id"])
    op.create_index("ix_knowledge_documents_category", "knowledge_documents", ["category"])
    op.create_index("ix_knowledge_documents_content_hash", "knowledge_documents", ["content_hash"])
    op.create_index("ix_knowledge_documents_index_status", "knowledge_documents", ["index_status"])
    op.create_index("ix_knowledge_documents_deleted_at", "knowledge_documents", ["deleted_at"])
    op.create_index(
        "ix_kdoc_project_kb_status",
        "knowledge_documents",
        ["project_id", "knowledge_base_id", "index_status"],
    )

    # 3. 创建文档版本表
    op.create_table(
        "knowledge_document_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("content_snapshot", sa.Text(), nullable=False, server_default=""),
        sa.Column("artifact_id", sa.Integer(), nullable=True),
        sa.Column("change_note", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("index_status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["document_id"], ["knowledge_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "version_number", name="uq_kdoc_version"),
    )
    op.create_index(
        "ix_knowledge_document_versions_document_id",
        "knowledge_document_versions",
        ["document_id"],
    )
    op.create_index(
        "ix_knowledge_document_versions_project_id",
        "knowledge_document_versions",
        ["project_id"],
    )

    # 4. 升级 knowledge_chunks 表（pgvector + TSVECTOR + pg_trgm + 结构化元数据）
    op.add_column("knowledge_chunks", sa.Column("knowledge_base_id", sa.Integer(), nullable=True))
    op.add_column(
        "knowledge_chunks",
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "knowledge_chunks",
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "knowledge_chunks",
        sa.Column("section_path", sa.String(length=500), nullable=False, server_default=""),
    )
    op.add_column("knowledge_chunks", sa.Column("page_number", sa.Integer(), nullable=True))
    op.add_column(
        "knowledge_chunks",
        sa.Column("chunk_type", sa.String(length=32), nullable=False, server_default="text"),
    )
    op.add_column(
        "knowledge_chunks",
        sa.Column("search_tokens", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column("knowledge_chunks", sa.Column("search_tsv", postgresql.TSVECTOR(), nullable=True))
    op.add_column("knowledge_chunks", sa.Column("embedding", Vector(), nullable=True))
    op.add_column("knowledge_chunks", sa.Column("embedding_dim", sa.Integer(), nullable=True))
    op.add_column(
        "knowledge_chunks",
        sa.Column("embedding_model", sa.String(length=160), nullable=False, server_default=""),
    )
    op.add_column(
        "knowledge_chunks",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_foreign_key(
        "fk_kchunk_knowledge_base_id",
        "knowledge_chunks",
        "knowledge_bases",
        ["knowledge_base_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_knowledge_chunks_knowledge_base_id", "knowledge_chunks", ["knowledge_base_id"])
    op.create_index("ix_knowledge_chunks_content_hash", "knowledge_chunks", ["content_hash"])
    op.create_index("ix_knowledge_chunks_embedding_dim", "knowledge_chunks", ["embedding_dim"])
    op.create_index("ix_knowledge_chunks_is_active", "knowledge_chunks", ["is_active"])
    op.create_index(
        "ix_kchunk_project_active",
        "knowledge_chunks",
        ["project_id", "knowledge_base_id", "is_active"],
    )
    op.create_index(
        "ix_kchunk_search_tsv_gin",
        "knowledge_chunks",
        ["search_tsv"],
        postgresql_using="gin",
    )
    op.execute(
        "CREATE INDEX ix_kchunk_search_tokens_trgm ON knowledge_chunks "
        "USING gin (search_tokens gin_trgm_ops);"
    )
    for dim in HNSW_DIMENSIONS:
        op.execute(
            f"CREATE INDEX ix_kchunk_emb_hnsw_{dim} ON knowledge_chunks "
            f"USING hnsw (((embedding)::vector({dim})) vector_cosine_ops) "
            f"WITH (m = 16, ef_construction = 64) "
            f"WHERE embedding_dim = {dim} AND is_active = true;"
        )


def downgrade() -> None:
    """回滚知识库 pgvector 与版本管理结构变更。"""
    for dim in HNSW_DIMENSIONS:
        op.execute(f"DROP INDEX IF EXISTS ix_kchunk_emb_hnsw_{dim};")
    op.execute("DROP INDEX IF EXISTS ix_kchunk_search_tokens_trgm;")
    op.drop_index("ix_kchunk_search_tsv_gin", table_name="knowledge_chunks")
    op.drop_index("ix_kchunk_project_active", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_is_active", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_embedding_dim", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_content_hash", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_knowledge_base_id", table_name="knowledge_chunks")
    op.drop_constraint("fk_kchunk_knowledge_base_id", "knowledge_chunks", type_="foreignkey")
    for col in (
        "is_active",
        "embedding_model",
        "embedding_dim",
        "embedding",
        "search_tsv",
        "search_tokens",
        "chunk_type",
        "page_number",
        "section_path",
        "content_hash",
        "version_number",
        "knowledge_base_id",
    ):
        op.drop_column("knowledge_chunks", col)

    op.drop_index("ix_knowledge_document_versions_project_id", table_name="knowledge_document_versions")
    op.drop_index("ix_knowledge_document_versions_document_id", table_name="knowledge_document_versions")
    op.drop_table("knowledge_document_versions")

    op.drop_index("ix_kdoc_project_kb_status", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_deleted_at", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_index_status", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_content_hash", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_category", table_name="knowledge_documents")
    op.drop_index("ix_knowledge_documents_knowledge_base_id", table_name="knowledge_documents")
    op.drop_constraint("fk_kdoc_last_job_id", "knowledge_documents", type_="foreignkey")
    op.drop_constraint("fk_kdoc_artifact_id", "knowledge_documents", type_="foreignkey")
    op.drop_constraint("fk_kdoc_knowledge_base_id", "knowledge_documents", type_="foreignkey")
    for col in (
        "updated_at",
        "deleted_at",
        "indexed_at",
        "last_job_id",
        "index_error",
        "index_status",
        "current_version",
        "content_hash",
        "artifact_id",
        "source_ref",
        "source_origin",
        "category",
        "knowledge_base_id",
    ):
        op.drop_column("knowledge_documents", col)

    op.drop_index("ix_knowledge_bases_project_category", table_name="knowledge_bases")
    op.drop_index("ix_knowledge_bases_deleted_at", table_name="knowledge_bases")
    op.drop_index("ix_knowledge_bases_project_id", table_name="knowledge_bases")
    op.drop_table("knowledge_bases")
