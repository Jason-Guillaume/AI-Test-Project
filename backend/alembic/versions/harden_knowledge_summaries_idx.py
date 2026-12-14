"""知识中心 V2 加固：增加摘要验证状态列与每作用域唯一当前态部分索引。

Revision ID: harden_knowledge_summaries_idx
Revises: add_knowledge_center_tables
Create Date: 2026-12-14
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "harden_knowledge_summaries_idx"
down_revision: Union[str, Sequence[str], None] = "add_knowledge_center_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 迁移前安全去重：若同一作用域存在多条 is_current=true，仅保留最大 revision_number，历史记录完整保留
    op.execute(
        sa.text(
            """
            WITH ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY project_id, scope_type, scope_key
                           ORDER BY revision_number DESC, id DESC
                       ) AS rn
                FROM knowledge_summaries
                WHERE is_current IS TRUE
            )
            UPDATE knowledge_summaries
            SET is_current = FALSE
            WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
            """
        )
    )
    op.add_column(
        "knowledge_summaries",
        sa.Column("verification_status", sa.String(length=32), nullable=False, server_default="unverified"),
    )
    op.create_index(
        "ix_knowledge_summaries_verification_status",
        "knowledge_summaries",
        ["verification_status"],
    )
    op.create_index(
        "uq_ksum_one_current_per_scope",
        "knowledge_summaries",
        ["project_id", "scope_type", "scope_key"],
        unique=True,
        postgresql_where=sa.text("is_current IS TRUE"),
    )


def downgrade() -> None:
    op.drop_index("uq_ksum_one_current_per_scope", table_name="knowledge_summaries")
    op.drop_index("ix_knowledge_summaries_verification_status", table_name="knowledge_summaries")
    op.drop_column("knowledge_summaries", "verification_status")
