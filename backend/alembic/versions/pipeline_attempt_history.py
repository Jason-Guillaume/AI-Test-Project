"""保留流水线单步骤的各次执行证据。"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "pipeline_attempt_history"
down_revision = "harden_job_retry_cancel_lease"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_step_runs", sa.Column("attempts", JSONB(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("pipeline_step_runs", "attempts")
