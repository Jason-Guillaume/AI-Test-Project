"""新增 SuperAgent 产品可用性与执行闭环持久化表及关联/租约字段。

Revision ID: add_superagent_closure
Revises: add_scheduled_ci_delivery
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "add_superagent_closure"
down_revision = "add_scheduled_ci_delivery"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
EMPTY_OBJ = sa.text("'{}'::jsonb")
EMPTY_ARR = sa.text("'[]'::jsonb")


def _upgrade_existing_agent_columns() -> None:
    op.add_column("model_configs", sa.Column("pricing_status", sa.String(24), nullable=False, server_default="unknown"))
    op.add_column("mcp_servers", sa.Column("tool_policies_json", JSONB, nullable=False, server_default=EMPTY_OBJ))
    op.add_column("agent_sessions", sa.Column("pinned_context_json", JSONB, nullable=False, server_default=EMPTY_OBJ))
    op.add_column("agent_sessions", sa.Column("last_message_preview", sa.Text(), nullable=False, server_default=""))
    op.add_column("agent_sessions", sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("agent_approvals", sa.Column("continuation_id", sa.Integer(), nullable=True))
    op.add_column("agent_approvals", sa.Column("tool_source", sa.String(32), nullable=False, server_default="platform"))
    op.add_column("agent_approvals", sa.Column("mcp_server_id", sa.Integer(), nullable=True))
    op.add_column("agent_approvals", sa.Column("tool_version", sa.String(32), nullable=False, server_default="1.0"))
    op.add_column("agent_approvals", sa.Column("idempotency_key", sa.String(120), nullable=True))
    op.add_column("agent_approvals", sa.Column("human_request_id", sa.Integer(), nullable=True))
    op.create_index("ix_agent_approvals_continuation_id", "agent_approvals", ["continuation_id"])
    op.create_index("ix_agent_approvals_idempotency_key", "agent_approvals", ["idempotency_key"])


def _upgrade_existing_workspace_columns() -> None:
    op.add_column("superagent_tasks", sa.Column("correlation_id", sa.String(64), nullable=False, server_default=""))
    op.add_column(
        "superagent_tasks",
        sa.Column("planning_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("superagent_tasks", sa.Column("planning_attempt_no", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("superagent_tasks", sa.Column("clarification_state_json", JSONB, nullable=False, server_default=EMPTY_OBJ))
    op.create_index("ix_superagent_tasks_correlation_id", "superagent_tasks", ["correlation_id"])

    op.add_column("superagent_plan_revisions", sa.Column("correlation_id", sa.String(64), nullable=False, server_default=""))
    op.add_column(
        "superagent_plan_revisions",
        sa.Column("planning_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("superagent_plan_revisions", sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("superagent_plan_revisions", sa.Column("input_snapshot_json", JSONB, nullable=False, server_default=EMPTY_OBJ))
    op.add_column("superagent_plan_revisions", sa.Column("lease_owner", sa.String(128), nullable=False, server_default=""))
    op.add_column("superagent_plan_revisions", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("superagent_worker_runs", sa.Column("correlation_id", sa.String(64), nullable=False, server_default=""))
    op.add_column("superagent_worker_runs", sa.Column("review_claim_id", sa.String(128), nullable=False, server_default=""))
    op.add_column("superagent_worker_runs", sa.Column("review_lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("superagent_worker_runs", sa.Column("review_attempt_no", sa.Integer(), nullable=False, server_default="0"))
    op.create_unique_constraint(
        "uq_sa_workers_task_plan_node", "superagent_worker_runs", ["task_id", "plan_version", "node_key"]
    )

    op.add_column("superagent_events", sa.Column("correlation_id", sa.String(64), nullable=False, server_default=""))
    op.add_column("superagent_events", sa.Column("attempt_no", sa.Integer(), nullable=True))
    op.add_column("superagent_events", sa.Column("plan_version", sa.Integer(), nullable=True))
    op.add_column("superagent_events", sa.Column("job_event_id", sa.Integer(), nullable=True))


def _create_idempotency_and_continuation_tables() -> None:
    op.create_table(
        "superagent_idempotency_records",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False, server_default="task"),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("response_json", JSONB, nullable=False, server_default=EMPTY_OBJ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "actor_user_id", "operation", "idempotency_key", name="uq_sa_idempotency_scope"),
    )
    op.create_index("ix_sa_idempotency_project_id", "superagent_idempotency_records", ["project_id"])
    op.create_index("ix_sa_idempotency_actor_user_id", "superagent_idempotency_records", ["actor_user_id"])
    op.create_index("ix_sa_idempotency_expires_at", "superagent_idempotency_records", ["expires_at"])

    op.create_table(
        "superagent_worker_continuations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("worker_run_id", sa.Integer(), sa.ForeignKey("superagent_worker_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_approval"),
        sa.Column("encrypted_messages_blob", sa.Text(), nullable=False, server_default=""),
        sa.Column("encrypted_args_blob", sa.Text(), nullable=False, server_default=""),
        sa.Column("deferred_calls_json", JSONB, nullable=False, server_default=EMPTY_ARR),
        sa.Column("model_snapshot_json", JSONB, nullable=False, server_default=EMPTY_OBJ),
        sa.Column("auth_context_json", JSONB, nullable=False, server_default=EMPTY_OBJ),
        sa.Column("loop_state_json", JSONB, nullable=False, server_default=EMPTY_OBJ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_worker_cont_project_id", "superagent_worker_continuations", ["project_id"])
    op.create_index("ix_sa_worker_cont_task_id", "superagent_worker_continuations", ["task_id"])
    op.create_index("ix_sa_worker_cont_worker_status", "superagent_worker_continuations", ["worker_run_id", "status"])


def _create_budget_and_artifact_tables() -> None:
    op.create_table(
        "superagent_budget_reservations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=True),
        sa.Column("worker_run_id", sa.Integer(), sa.ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("role_name", sa.String(40), nullable=False, server_default="worker"),
        sa.Column("provider", sa.String(64), nullable=False, server_default=""),
        sa.Column("model_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("pricing_status", sa.String(24), nullable=False, server_default="unknown"),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("actual_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("actual_cost_usd", sa.Float(), nullable=False, server_default="0"),
        sa.Column("usage_source", sa.String(24), nullable=False, server_default="reserved"),
        sa.Column("status", sa.String(24), nullable=False, server_default="reserved"),
        sa.Column("lease_token", sa.String(64), nullable=False, server_default=""),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_budget_res_task_status", "superagent_budget_reservations", ["task_id", "status"])
    op.create_index("ix_sa_budget_res_scope_status", "superagent_budget_reservations", ["organization_id", "project_id", "provider", "status"])
    op.create_index("ix_sa_budget_res_lease", "superagent_budget_reservations", ["lease_expires_at"])

    op.create_table(
        "superagent_artifact_item_commits",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artifact_id", sa.Integer(), sa.ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_id", sa.String(128), nullable=False),
        sa.Column("resource_type", sa.String(48), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("resource_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("committed_revision_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("committed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("artifact_id", "item_id", name="uq_sa_artifact_item_commit"),
    )
    op.create_index("ix_sa_artifact_item_res", "superagent_artifact_item_commits", ["project_id", "resource_type", "resource_id"])

    op.create_table(
        "superagent_file_write_intents",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artifact_id", sa.Integer(), sa.ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("item_id", sa.String(128), nullable=False),
        sa.Column("target_path", sa.String(512), nullable=False),
        sa.Column("existed_before", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("previous_content_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("backup_storage_path", sa.String(512), nullable=False, server_default=""),
        sa.Column("new_content_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="staged"),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_file_intent_status", "superagent_file_write_intents", ["project_id", "status"])


def upgrade() -> None:
    _upgrade_existing_agent_columns()
    _upgrade_existing_workspace_columns()
    _create_idempotency_and_continuation_tables()
    _create_budget_and_artifact_tables()


def downgrade() -> None:
    op.drop_index("ix_sa_file_intent_status", table_name="superagent_file_write_intents")
    op.drop_table("superagent_file_write_intents")
    op.drop_index("ix_sa_artifact_item_res", table_name="superagent_artifact_item_commits")
    op.drop_table("superagent_artifact_item_commits")
    op.drop_index("ix_sa_budget_res_lease", table_name="superagent_budget_reservations")
    op.drop_index("ix_sa_budget_res_scope_status", table_name="superagent_budget_reservations")
    op.drop_index("ix_sa_budget_res_task_status", table_name="superagent_budget_reservations")
    op.drop_table("superagent_budget_reservations")
    op.drop_index("ix_sa_worker_cont_worker_status", table_name="superagent_worker_continuations")
    op.drop_index("ix_sa_worker_cont_task_id", table_name="superagent_worker_continuations")
    op.drop_index("ix_sa_worker_cont_project_id", table_name="superagent_worker_continuations")
    op.drop_table("superagent_worker_continuations")
    op.drop_index("ix_sa_idempotency_expires_at", table_name="superagent_idempotency_records")
    op.drop_index("ix_sa_idempotency_actor_user_id", table_name="superagent_idempotency_records")
    op.drop_index("ix_sa_idempotency_project_id", table_name="superagent_idempotency_records")
    op.drop_table("superagent_idempotency_records")

    for col in ("job_event_id", "plan_version", "attempt_no", "correlation_id"):
        op.drop_column("superagent_events", col)
    op.drop_constraint("uq_sa_workers_task_plan_node", "superagent_worker_runs", type_="unique")
    for col in ("review_attempt_no", "review_lease_expires_at", "review_claim_id", "correlation_id"):
        op.drop_column("superagent_worker_runs", col)
    for col in ("lease_expires_at", "lease_owner", "input_snapshot_json", "attempt_no", "planning_job_id", "correlation_id"):
        op.drop_column("superagent_plan_revisions", col)
    op.drop_index("ix_superagent_tasks_correlation_id", table_name="superagent_tasks")
    for col in ("clarification_state_json", "planning_attempt_no", "planning_job_id", "correlation_id"):
        op.drop_column("superagent_tasks", col)

    op.drop_index("ix_agent_approvals_idempotency_key", table_name="agent_approvals")
    op.drop_index("ix_agent_approvals_continuation_id", table_name="agent_approvals")
    for col in ("human_request_id", "idempotency_key", "tool_version", "mcp_server_id", "tool_source", "continuation_id"):
        op.drop_column("agent_approvals", col)
    for col in ("last_activity_at", "last_message_preview", "pinned_context_json"):
        op.drop_column("agent_sessions", col)
    op.drop_column("mcp_servers", "tool_policies_json")
    op.drop_column("model_configs", "pricing_status")
