"""新增 SuperAgent 可靠性加固最小持久化字段与游标分页索引（零新增表）。

Revision ID: add_superagent_reliability_cols
Revises: add_superagent_closure
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "add_superagent_reliability_cols"
down_revision = "add_superagent_closure"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
EMPTY_OBJ = sa.text("'{}'::jsonb")


def upgrade() -> None:
    op.create_index("ix_agent_messages_session_id_id", "agent_messages", ["session_id", "id"])

    op.add_column(
        "superagent_idempotency_records",
        sa.Column("status", sa.String(24), nullable=False, server_default="completed"),
    )
    op.add_column(
        "superagent_idempotency_records",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "superagent_idempotency_records",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_sa_idempotency_op_status",
        "superagent_idempotency_records",
        ["project_id", "operation", "status"],
    )

    op.add_column("agent_approvals", sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("agent_approvals", sa.Column("operation_id", sa.String(64), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("claim_token", sa.String(64), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("agent_approvals", sa.Column("receipt_json", JSONB, nullable=False, server_default=EMPTY_OBJ))
    op.create_index("ix_agent_approvals_operation_id", "agent_approvals", ["operation_id"])

    op.add_column("tool_execution_logs", sa.Column("operation_id", sa.String(64), nullable=False, server_default=""))

    op.add_column(
        "superagent_budget_reservations",
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=True),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("pricing_version", sa.String(48), nullable=False, server_default=""),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("pricing_source", sa.String(32), nullable=False, server_default="model_config"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("currency", sa.String(8), nullable=False, server_default="USD"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("request_seq", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("estimated_cost_usd", sa.Numeric(14, 6), nullable=False, server_default="0"),
    )
    op.add_column(
        "superagent_budget_reservations",
        sa.Column("actual_billed_cost_usd", sa.Numeric(14, 6), nullable=True),
    )
    op.create_index("ix_sa_budget_res_session_id", "superagent_budget_reservations", ["session_id"])
    op.create_index("ix_sa_budget_res_session_status", "superagent_budget_reservations", ["session_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_sa_budget_res_session_status", table_name="superagent_budget_reservations")
    op.drop_index("ix_sa_budget_res_session_id", table_name="superagent_budget_reservations")
    for col in (
        "actual_billed_cost_usd",
        "estimated_cost_usd",
        "reasoning_tokens",
        "cached_tokens",
        "output_tokens",
        "input_tokens",
        "request_seq",
        "currency",
        "pricing_source",
        "pricing_version",
        "session_id",
    ):
        op.drop_column("superagent_budget_reservations", col)

    op.drop_column("tool_execution_logs", "operation_id")

    op.drop_index("ix_agent_approvals_operation_id", table_name="agent_approvals")
    for col in ("receipt_json", "claim_expires_at", "claim_token", "operation_id", "attempt_no"):
        op.drop_column("agent_approvals", col)

    op.drop_index("ix_sa_idempotency_op_status", table_name="superagent_idempotency_records")
    for col in ("updated_at", "lease_expires_at", "status"):
        op.drop_column("superagent_idempotency_records", col)

    op.drop_index("ix_agent_messages_session_id_id", table_name="agent_messages")
