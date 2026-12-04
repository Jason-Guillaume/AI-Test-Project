"""新增知识库索引代际、Embedding 配置指纹、分块策略及独立解析/关键词/向量覆盖状态字段。

Revision ID: add_rag_ecosystem_cols
Revises: add_superagent_reliability_cols
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "add_rag_ecosystem_cols"
down_revision = "add_superagent_reliability_cols"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
EMPTY_OBJ = sa.text("'{}'::jsonb")
EMPTY_ARR = sa.text("'[]'::jsonb")


def upgrade() -> None:
    # 1. knowledge_bases：代际冻结指纹、重建标志与分块策略配置
    op.add_column("knowledge_bases", sa.Column("active_index_generation", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("knowledge_bases", sa.Column("active_embedding_fingerprint", sa.String(128), nullable=False, server_default=""))
    op.add_column("knowledge_bases", sa.Column("active_embedding_dim", sa.Integer(), nullable=True))
    op.add_column("knowledge_bases", sa.Column("active_embedding_model", sa.String(160), nullable=False, server_default=""))
    op.add_column(
        "knowledge_bases",
        sa.Column(
            "active_embedding_model_id",
            sa.Integer(),
            sa.ForeignKey("model_configs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("knowledge_bases", sa.Column("rebuild_required", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("knowledge_bases", sa.Column("rebuild_reason", sa.String(255), nullable=False, server_default=""))
    op.add_column("knowledge_bases", sa.Column("chunking_config_json", JSONB, nullable=False, server_default=EMPTY_OBJ))

    # 2. knowledge_documents：独立解析/关键词/向量状态与所用解析/分块器记录
    op.add_column("knowledge_documents", sa.Column("parse_status", sa.String(24), nullable=False, server_default="pending"))
    op.add_column("knowledge_documents", sa.Column("keyword_status", sa.String(24), nullable=False, server_default="pending"))
    op.add_column("knowledge_documents", sa.Column("vector_status", sa.String(24), nullable=False, server_default="pending"))
    op.add_column("knowledge_documents", sa.Column("parser_used", sa.String(64), nullable=False, server_default=""))
    op.add_column("knowledge_documents", sa.Column("chunker_used", sa.String(64), nullable=False, server_default=""))
    op.add_column("knowledge_documents", sa.Column("index_generation", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("knowledge_documents", sa.Column("embedding_fingerprint", sa.String(128), nullable=False, server_default=""))
    op.add_column("knowledge_documents", sa.Column("vector_chunk_count", sa.Integer(), nullable=False, server_default="0"))

    # 3. knowledge_chunks：代际、向量指纹与 Docling 文档节点溯源引用
    op.add_column("knowledge_chunks", sa.Column("index_generation", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("knowledge_chunks", sa.Column("embedding_fingerprint", sa.String(128), nullable=False, server_default=""))
    op.add_column("knowledge_chunks", sa.Column("doc_item_refs", JSONB, nullable=False, server_default=EMPTY_ARR))
    op.create_index("ix_knowledge_chunks_index_generation", "knowledge_chunks", ["index_generation"])
    op.create_index("ix_knowledge_chunks_embedding_fingerprint", "knowledge_chunks", ["embedding_fingerprint"])
    op.create_index(
        "ix_kchunk_project_gen_fp",
        "knowledge_chunks",
        ["project_id", "knowledge_base_id", "index_generation", "embedding_fingerprint", "is_active"],
    )


def downgrade() -> None:
    op.drop_index("ix_kchunk_project_gen_fp", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_embedding_fingerprint", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_index_generation", table_name="knowledge_chunks")
    op.drop_column("knowledge_chunks", "doc_item_refs")
    op.drop_column("knowledge_chunks", "embedding_fingerprint")
    op.drop_column("knowledge_chunks", "index_generation")

    op.drop_column("knowledge_documents", "vector_chunk_count")
    op.drop_column("knowledge_documents", "embedding_fingerprint")
    op.drop_column("knowledge_documents", "index_generation")
    op.drop_column("knowledge_documents", "chunker_used")
    op.drop_column("knowledge_documents", "parser_used")
    op.drop_column("knowledge_documents", "vector_status")
    op.drop_column("knowledge_documents", "keyword_status")
    op.drop_column("knowledge_documents", "parse_status")

    op.drop_column("knowledge_bases", "chunking_config_json")
    op.drop_column("knowledge_bases", "rebuild_reason")
    op.drop_column("knowledge_bases", "rebuild_required")
    op.drop_column("knowledge_bases", "active_embedding_model_id")
    op.drop_column("knowledge_bases", "active_embedding_model")
    op.drop_column("knowledge_bases", "active_embedding_dim")
    op.drop_column("knowledge_bases", "active_embedding_fingerprint")
    op.drop_column("knowledge_bases", "active_index_generation")
