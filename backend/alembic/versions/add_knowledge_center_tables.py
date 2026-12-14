"""新增知识中心阅读章节投影表与证据摘要表，并扩展知识库摘要模型配置列。

Revision ID: add_knowledge_center_tables
Revises: pipeline_attempt_history
Create Date: 2026-12-14
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "add_knowledge_center_tables"
down_revision: Union[str, Sequence[str], None] = "pipeline_attempt_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "knowledge_bases",
        sa.Column("summary_model_id", sa.Integer(), sa.ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "knowledge_bases",
        sa.Column(
            "summary_config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "knowledge_sections",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "knowledge_base_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_bases.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "document_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("projection_revision", sa.String(length=64), nullable=False),
        sa.Column(
            "parent_section_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_sections.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("section_key", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("heading_path", sa.String(length=600), nullable=False, server_default=""),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("source_block_start", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_block_end", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("page_start", sa.Integer(), nullable=True),
        sa.Column("page_end", sa.Integer(), nullable=True),
        sa.Column("normalized_text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "blocks_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("source_content_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("parser_fingerprint", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "document_id",
            "document_version",
            "projection_revision",
            "section_key",
            name="uq_ksec_doc_ver_proj_key",
        ),
    )
    op.create_index("ix_knowledge_sections_project_id", "knowledge_sections", ["project_id"])
    op.create_index("ix_knowledge_sections_knowledge_base_id", "knowledge_sections", ["knowledge_base_id"])
    op.create_index("ix_knowledge_sections_document_id", "knowledge_sections", ["document_id"])
    op.create_index("ix_knowledge_sections_parent_section_id", "knowledge_sections", ["parent_section_id"])
    op.create_index("ix_knowledge_sections_is_active", "knowledge_sections", ["is_active"])
    op.create_index(
        "ix_ksec_doc_ver_active_ord",
        "knowledge_sections",
        ["document_id", "document_version", "is_active", "parent_section_id", "ordinal"],
    )
    op.create_index("ix_ksec_project_active", "knowledge_sections", ["project_id", "knowledge_base_id", "is_active"])

    op.create_table(
        "knowledge_summaries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "knowledge_base_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_bases.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("scope_type", sa.String(length=24), nullable=False),
        sa.Column("scope_key", sa.String(length=200), nullable=False),
        sa.Column(
            "document_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("document_version", sa.Integer(), nullable=True),
        sa.Column(
            "section_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_sections.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("projection_revision", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("revision_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "supersedes_summary_id",
            sa.Integer(),
            sa.ForeignKey("knowledge_summaries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("input_manifest_hash", sa.String(length=64), nullable=False, server_default=""),
        sa.Column(
            "source_manifest_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("prompt_version", sa.String(length=32), nullable=False, server_default="kc-summary-v1"),
        sa.Column("output_schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "model_config_id",
            sa.Integer(),
            sa.ForeignKey("model_configs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("model_fingerprint", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("idempotency_fingerprint", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("generation_status", sa.String(length=24), nullable=False, server_default="not_generated"),
        sa.Column("stale_reason", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("failure_category", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("failure_message", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "summary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("summary_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("coverage_processed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("coverage_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("review_status", sa.String(length=24), nullable=False, server_default="not_reviewed"),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_comment", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("review_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "usage_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "scope_type", "scope_key", "revision_number", name="uq_ksum_scope_rev"),
    )
    op.create_index("ix_knowledge_summaries_project_id", "knowledge_summaries", ["project_id"])
    op.create_index("ix_knowledge_summaries_knowledge_base_id", "knowledge_summaries", ["knowledge_base_id"])
    op.create_index("ix_knowledge_summaries_document_id", "knowledge_summaries", ["document_id"])
    op.create_index("ix_knowledge_summaries_section_id", "knowledge_summaries", ["section_id"])
    op.create_index("ix_knowledge_summaries_is_current", "knowledge_summaries", ["is_current"])
    op.create_index("ix_knowledge_summaries_idempotency_fingerprint", "knowledge_summaries", ["idempotency_fingerprint"])
    op.create_index("ix_knowledge_summaries_job_id", "knowledge_summaries", ["job_id"])
    op.create_index(
        "ix_ksum_project_scope_current",
        "knowledge_summaries",
        ["project_id", "scope_type", "scope_key", "is_current"],
    )
    op.create_index(
        "ix_ksum_project_kb_status",
        "knowledge_summaries",
        ["project_id", "knowledge_base_id", "generation_status", "review_status"],
    )
    op.create_index("ix_ksum_doc_ver_current", "knowledge_summaries", ["document_id", "document_version", "is_current"])


def downgrade() -> None:
    op.drop_table("knowledge_summaries")
    op.drop_table("knowledge_sections")
    op.drop_column("knowledge_bases", "summary_config_json")
    op.drop_column("knowledge_bases", "summary_model_id")
