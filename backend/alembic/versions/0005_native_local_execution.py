"""原生任务调度引擎、授权本地项目与本地 DAG 流水线数据表迁移。

注意：遵循历史数据保护原则，本迁移不直接 DROP 历史 ci_connections 表与外部 CI 旧列；
旧表/旧列的最终下线清理交由架构负责人统一审核后执行。

Revision ID: 0005_native_local_execution
Revises: 0004_quality_mgmt
Create Date: 2026-12-01 13:34:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_native_local_execution"
down_revision: Union[str, Sequence[str], None] = "0004_quality_mgmt"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. 扩展唯一统一任务表 jobs（新增优先级、并发键、依赖、租约心跳、审批、取消与结果摘要）
    op.add_column("jobs", sa.Column("priority", sa.Integer(), nullable=False, server_default="50"))
    op.add_column("jobs", sa.Column("concurrency_key", sa.String(length=120), nullable=False, server_default=""))
    op.add_column(
        "jobs",
        sa.Column("depends_on_job_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("jobs", sa.Column("lease_seconds", sa.Integer(), nullable=False, server_default="60"))
    op.add_column("jobs", sa.Column("worker_id", sa.String(length=120), nullable=False, server_default=""))
    op.add_column("jobs", sa.Column("pid", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("jobs", sa.Column("require_approval", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("jobs", sa.Column("approval_status", sa.String(length=24), nullable=False, server_default="none"))
    op.add_column("jobs", sa.Column("approved_by", sa.Integer(), nullable=True))
    op.add_column("jobs", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("jobs", sa.Column("approval_comment", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "jobs",
        sa.Column("result_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
    )
    op.add_column(
        "jobs",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_foreign_key("fk_jobs_approved_by_users", "jobs", "users", ["approved_by"], ["id"], ondelete="SET NULL")
    op.create_index("ix_jobs_status_priority_created", "jobs", ["status", "priority", "created_at"])
    op.create_index("ix_jobs_lease_expires_at", "jobs", ["lease_expires_at"])

    # 2. 新建统一任务事件流表 job_events
    op.create_table(
        "job_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("data_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id", "id"])
    op.create_index("ix_job_events_project_id", "job_events", ["project_id"])
    op.create_index("ix_job_events_event_type", "job_events", ["event_type"])

    # 3. 新建项目级执行资源配额表 project_execution_quotas
    op.create_table(
        "project_execution_quotas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("max_concurrent_jobs", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("max_daily_jobs", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("max_timeout_seconds", sa.Integer(), nullable=False, server_default="3600"),
        sa.Column("max_memory_mb", sa.Integer(), nullable=False, server_default="2048"),
        sa.Column("max_cpu_seconds", sa.Integer(), nullable=False, server_default="1800"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id"),
    )
    op.create_index("ix_project_execution_quotas_project_id", "project_execution_quotas", ["project_id"], unique=True)

    # 4. 新建授权本地项目工作区表 local_projects
    op.create_table(
        "local_projects",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("root_path", sa.String(length=600), nullable=False),
        sa.Column("default_branch", sa.String(length=120), nullable=False, server_default="main"),
        sa.Column("remote_git_url", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("detected_profile", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("env_vars", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("secret_env_encrypted", sa.Text(), nullable=False, server_default=""),
        sa.Column("runtime_config", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("artifact_globs", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "name", name="uq_local_projects_project_name"),
    )
    op.create_index("ix_local_projects_project_id", "local_projects", ["project_id"])

    # 5. 扩展 pipelines 表（保留历史列不破坏旧数据，放宽旧列 external_pipeline_id 非空约束以便新写入）
    op.alter_column(
        "pipelines",
        "external_pipeline_id",
        existing_type=sa.String(length=200),
        nullable=True,
        server_default="",
    )
    op.add_column("pipelines", sa.Column("local_project_id", sa.Integer(), nullable=True))
    op.add_column("pipelines", sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"))
    op.add_column("pipelines", sa.Column("current_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("pipelines", sa.Column("published_version", sa.Integer(), nullable=True))
    op.add_column("pipelines", sa.Column("definition_format", sa.String(length=24), nullable=False, server_default="yaml"))
    op.add_column("pipelines", sa.Column("definition_yaml", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "pipelines",
        sa.Column("definition_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
    )
    op.add_column("pipelines", sa.Column("fail_fast", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("pipelines", sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="600"))
    op.add_column("pipelines", sa.Column("max_retries", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("pipelines", sa.Column("is_idempotent", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("pipelines", sa.Column("require_approval", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("pipelines", sa.Column("schedule_cron", sa.String(length=120), nullable=False, server_default=""))
    op.add_column("pipelines", sa.Column("schedule_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("pipelines", sa.Column("created_by", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_pipelines_local_project_id", "pipelines", "local_projects", ["local_project_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_pipelines_created_by_users", "pipelines", "users", ["created_by"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_pipelines_project_status", "pipelines", ["project_id", "status"])
    op.create_index("ix_pipelines_local_project_id", "pipelines", ["local_project_id"])

    # 6. 新建流水线版本快照表 pipeline_versions
    op.create_table(
        "pipeline_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("pipeline_id", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("definition_format", sa.String(length=24), nullable=False, server_default="yaml"),
        sa.Column("definition_yaml", sa.Text(), nullable=False, server_default=""),
        sa.Column("definition_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("change_note", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["pipeline_id"], ["pipelines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pipeline_id", "version_number", name="uq_pipeline_version_num"),
    )
    op.create_index("ix_pipeline_versions_pipeline_id", "pipeline_versions", ["pipeline_id"])

    # 7. 新建流水线执行历史表 pipeline_runs
    op.create_table(
        "pipeline_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("pipeline_id", sa.Integer(), nullable=False),
        sa.Column("local_project_id", sa.Integer(), nullable=True),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("test_run_id", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("trigger_source", sa.String(length=24), nullable=False, server_default="manual"),
        sa.Column("parent_run_id", sa.Integer(), nullable=True),
        sa.Column("branch", sa.String(length=120), nullable=False, server_default="main"),
        sa.Column("params_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("workspace_run_dir", sa.String(length=600), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("log_artifact_id", sa.Integer(), nullable=True),
        sa.Column("allure_artifact_id", sa.Integer(), nullable=True),
        sa.Column("report_id", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("triggered_by", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pipeline_id"], ["pipelines.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["local_project_id"], ["local_projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["test_run_id"], ["test_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parent_run_id"], ["pipeline_runs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["log_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["allure_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["triggered_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pipeline_runs_pipeline_created", "pipeline_runs", ["pipeline_id", "created_at"])
    op.create_index("ix_pipeline_runs_job_id", "pipeline_runs", ["job_id"])
    op.create_index("ix_pipeline_runs_test_run_id", "pipeline_runs", ["test_run_id"])
    op.create_index("ix_pipeline_runs_status", "pipeline_runs", ["status"])

    # 8. 新建流水线步骤执行明细表 pipeline_step_runs
    op.create_table(
        "pipeline_step_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("pipeline_run_id", sa.Integer(), nullable=False),
        sa.Column("step_key", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("command", sa.Text(), nullable=False, server_default=""),
        sa.Column("depends_on", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("log_storage_path", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("log_artifact_id", sa.Integer(), nullable=True),
        sa.Column("output_vars", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["pipeline_run_id"], ["pipeline_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["log_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pipeline_step_runs_run_step", "pipeline_step_runs", ["pipeline_run_id", "step_key"])


def downgrade() -> None:
    op.drop_table("pipeline_step_runs")
    op.drop_table("pipeline_runs")
    op.drop_table("pipeline_versions")
    op.drop_index("ix_pipelines_local_project_id", table_name="pipelines")
    op.drop_index("ix_pipelines_project_status", table_name="pipelines")
    op.drop_constraint("fk_pipelines_created_by_users", "pipelines", type_="foreignkey")
    op.drop_constraint("fk_pipelines_local_project_id", "pipelines", type_="foreignkey")
    for col in (
        "created_by",
        "schedule_enabled",
        "schedule_cron",
        "require_approval",
        "is_idempotent",
        "max_retries",
        "timeout_seconds",
        "fail_fast",
        "definition_json",
        "definition_yaml",
        "definition_format",
        "published_version",
        "current_version",
        "status",
        "local_project_id",
    ):
        op.drop_column("pipelines", col)
    op.drop_table("local_projects")
    op.drop_table("project_execution_quotas")
    op.drop_table("job_events")
    op.drop_index("ix_jobs_lease_expires_at", table_name="jobs")
    op.drop_index("ix_jobs_status_priority_created", table_name="jobs")
    op.drop_constraint("fk_jobs_approved_by_users", "jobs", type_="foreignkey")
    for col in (
        "updated_at",
        "result_summary",
        "approval_comment",
        "approved_at",
        "approved_by",
        "approval_status",
        "require_approval",
        "cancel_requested",
        "lease_expires_at",
        "heartbeat_at",
        "pid",
        "worker_id",
        "lease_seconds",
        "depends_on_job_ids",
        "concurrency_key",
        "priority",
    ):
        op.drop_column("jobs", col)
