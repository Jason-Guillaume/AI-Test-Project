"""为 jobs 表补充 cancel_requested_at 与 next_retry_at 字段，支撑协作式取消与延迟重试。"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "harden_job_retry_cancel_lease"
down_revision: str | Sequence[str] | None = "add_web_assets_and_bindings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_jobs_next_retry_at", "jobs", ["next_retry_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_jobs_next_retry_at", table_name="jobs")
    op.drop_column("jobs", "cancel_requested_at")
    op.drop_column("jobs", "next_retry_at")
