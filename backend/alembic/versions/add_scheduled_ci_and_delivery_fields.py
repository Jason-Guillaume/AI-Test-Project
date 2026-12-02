"""新增定时 CI 流水线调度、Git 提交追踪、Allure 版本发布与飞书卡片投递字段。

Revision ID: add_scheduled_ci_delivery
Revises: add_superagent_workspace_tables
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "add_scheduled_ci_delivery"
down_revision = "add_superagent_workspace_tables"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _upgrade_pipelines_and_runs() -> None:
    op.add_column("pipelines", sa.Column("schedule_timezone", sa.String(64), nullable=False, server_default="UTC"))
    op.add_column("pipelines", sa.Column("schedule_branch", sa.String(120), nullable=False, server_default=""))
    op.add_column(
        "pipelines",
        sa.Column("schedule_environment_id", sa.Integer(), sa.ForeignKey("environments.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("pipelines", sa.Column("schedule_overlap_policy", sa.String(24), nullable=False, server_default="skip"))
    op.add_column("pipelines", sa.Column("schedule_misfire_grace_seconds", sa.Integer(), nullable=False, server_default="300"))
    op.add_column("pipelines", sa.Column("schedule_revision", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("pipelines", sa.Column("schedule_last_triggered_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pipelines", sa.Column("schedule_last_skip_reason", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "pipelines",
        sa.Column("schedule_service_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "pipelines",
        sa.Column("notify_channel_id", sa.Integer(), sa.ForeignKey("notification_channels.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "pipelines",
        sa.Column("notify_on_events", JSONB, nullable=False, server_default=sa.text("'[\"succeeded\", \"failed\", \"timed_out\"]'::jsonb")),
    )
    op.add_column("pipelines", sa.Column("notify_mention_all", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("pipelines", sa.Column("report_share_ttl_hours", sa.Integer(), nullable=False, server_default="168"))

    op.add_column(
        "pipeline_runs",
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("environments.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "pipeline_runs",
        sa.Column("repository_id", sa.Integer(), sa.ForeignKey("git_repositories.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("pipeline_runs", sa.Column("requested_commit_sha", sa.String(64), nullable=False, server_default=""))
    op.add_column("pipeline_runs", sa.Column("resolved_commit_sha", sa.String(64), nullable=False, server_default=""))
    op.add_column("pipeline_runs", sa.Column("schedule_occurrence_key", sa.String(200), nullable=True))
    op.add_column("pipeline_runs", sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "pipeline_runs",
        sa.Column("allure_version_id", sa.Integer(), sa.ForeignKey("allure_report_versions.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("pipeline_runs", sa.Column("allure_report_status", sa.String(24), nullable=False, server_default=""))
    op.add_column("pipeline_runs", sa.Column("allure_report_error", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "pipeline_runs",
        sa.Column("report_share_id", sa.Integer(), sa.ForeignKey("public_reports.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "pipeline_runs",
        sa.Column("canonical_summary_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_pipeline_runs_schedule_occurrence_key", "pipeline_runs", ["schedule_occurrence_key"], unique=True)


def _upgrade_schedule_events_reports_and_deliveries() -> None:
    op.create_table(
        "pipeline_schedule_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("pipeline_id", sa.Integer(), sa.ForeignKey("pipelines.id", ondelete="CASCADE"), nullable=False),
        sa.Column("occurrence_key", sa.String(200), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("pipeline_run_id", sa.Integer(), sa.ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_pipeline_schedule_events_project_id", "pipeline_schedule_events", ["project_id"])
    op.create_index("ix_pipeline_schedule_events_pipeline_id", "pipeline_schedule_events", ["pipeline_id"])
    op.create_index("ix_pipeline_schedule_events_occurrence_key", "pipeline_schedule_events", ["occurrence_key"], unique=True)
    op.create_index("ix_pipeline_schedule_events_outcome", "pipeline_schedule_events", ["outcome"])
    op.create_index("ix_pipeline_schedule_events_pipeline_created", "pipeline_schedule_events", ["pipeline_id", "created_at"])

    op.add_column(
        "allure_report_versions",
        sa.Column("pipeline_id", sa.Integer(), sa.ForeignKey("pipelines.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "allure_report_versions",
        sa.Column("environment_id", sa.Integer(), sa.ForeignKey("environments.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "allure_report_versions",
        sa.Column("canonical_summary_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_allure_report_versions_pipeline_id", "allure_report_versions", ["pipeline_id"])

    op.add_column(
        "notification_deliveries",
        sa.Column("pipeline_run_id", sa.Integer(), sa.ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("notification_deliveries", sa.Column("delivery_key", sa.String(200), nullable=True))
    op.add_column(
        "notification_deliveries",
        sa.Column("payload_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column("notification_deliveries", sa.Column("business_code", sa.Integer(), nullable=True))
    op.add_column("notification_deliveries", sa.Column("business_message", sa.String(300), nullable=False, server_default=""))
    op.add_column("notification_deliveries", sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("notification_deliveries", sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_notification_deliveries_pipeline_run_id", "notification_deliveries", ["pipeline_run_id"])
    op.create_index("ix_notification_deliveries_delivery_key", "notification_deliveries", ["delivery_key"], unique=True)


def upgrade() -> None:
    _upgrade_pipelines_and_runs()
    _upgrade_schedule_events_reports_and_deliveries()


def downgrade() -> None:
    op.drop_index("ix_notification_deliveries_delivery_key", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_pipeline_run_id", table_name="notification_deliveries")
    for col in ("last_attempt_at", "attempt_count", "business_message", "business_code", "payload_json", "delivery_key", "pipeline_run_id"):
        op.drop_column("notification_deliveries", col)

    op.drop_index("ix_allure_report_versions_pipeline_id", table_name="allure_report_versions")
    for col in ("canonical_summary_json", "environment_id", "pipeline_id"):
        op.drop_column("allure_report_versions", col)

    op.drop_table("pipeline_schedule_events")

    op.drop_index("ix_pipeline_runs_schedule_occurrence_key", table_name="pipeline_runs")
    for col in (
        "canonical_summary_json",
        "report_share_id",
        "allure_report_error",
        "allure_report_status",
        "allure_version_id",
        "scheduled_for",
        "schedule_occurrence_key",
        "resolved_commit_sha",
        "requested_commit_sha",
        "repository_id",
        "environment_id",
    ):
        op.drop_column("pipeline_runs", col)

    for col in (
        "report_share_ttl_hours",
        "notify_mention_all",
        "notify_on_events",
        "notify_channel_id",
        "schedule_service_user_id",
        "schedule_last_skip_reason",
        "schedule_last_triggered_at",
        "schedule_revision",
        "schedule_misfire_grace_seconds",
        "schedule_overlap_policy",
        "schedule_environment_id",
        "schedule_branch",
        "schedule_timezone",
    ):
        op.drop_column("pipelines", col)
