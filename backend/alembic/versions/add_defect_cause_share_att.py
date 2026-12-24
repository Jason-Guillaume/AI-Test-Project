"""新增缺陷原因记录字段与分享批次附件开关。

Revision ID: add_defect_cause_share_att
Revises: harden_knowledge_summaries_idx
Create Date: 2026-12-24 15:05:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "add_defect_cause_share_att"
down_revision = "harden_knowledge_summaries_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("defects", sa.Column("root_cause", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "defect_share_batches",
        sa.Column("include_attachments", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("defect_share_batches", "include_attachments")
    op.drop_column("defects", "root_cause")
