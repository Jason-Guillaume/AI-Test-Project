"""新增 SuperAgent 协作工作空间核心表、作业关系列、脚本版本表与软删接口部分唯一索引。

Revision ID: add_superagent_workspace_tables
Revises: drop_ai_evaluation_tables
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "add_superagent_workspace_tables"
down_revision = "drop_ai_evaluation_tables"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _upgrade_existing_tables() -> None:
    # 1. jobs 扩展父子任务树、细粒度 phase 与安全暂停控制列
    op.add_column("jobs", sa.Column("parent_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True))
    op.add_column("jobs", sa.Column("root_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True))
    op.add_column("jobs", sa.Column("phase", sa.String(32), nullable=False, server_default="queued"))
    op.add_column("jobs", sa.Column("status_reason", sa.Text(), nullable=False, server_default=""))
    op.add_column("jobs", sa.Column("pause_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("jobs", sa.Column("role_name", sa.String(64), nullable=False, server_default=""))
    op.add_column("jobs", sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("jobs", sa.Column("effective_config_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("jobs", sa.Column("usage_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.create_index("ix_jobs_parent_job_id", "jobs", ["parent_job_id"])
    op.create_index("ix_jobs_root_job_id", "jobs", ["root_job_id"])

    # 2. model_configs 估算成本与能力探针结果
    op.add_column("model_configs", sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"))
    op.add_column("model_configs", sa.Column("capability_probe_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))

    # 3. agent_configs 角色分类、备用模型、知识库绑定与软删除
    op.add_column("agent_configs", sa.Column("role_type", sa.String(32), nullable=False, server_default="worker"))
    op.add_column("agent_configs", sa.Column("fallback_model_id", sa.Integer(), sa.ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True))
    op.add_column("agent_configs", sa.Column("knowledge_base_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("agent_configs", sa.Column("execution_policy_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("agent_configs", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_agent_configs_deleted_at", "agent_configs", ["deleted_at"])

    # 4. agent_sessions 页面上下文、关联活跃任务与乐观锁 revision
    op.add_column("agent_sessions", sa.Column("page_context_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("agent_sessions", sa.Column("active_task_id", sa.Integer(), nullable=True))
    op.add_column("agent_sessions", sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
    op.create_index("ix_agent_sessions_active_task_id", "agent_sessions", ["active_task_id"])

    # 5. agent_approvals 范围版本绑定与乐观锁
    op.add_column("agent_approvals", sa.Column("task_id", sa.Integer(), nullable=True))
    op.add_column("agent_approvals", sa.Column("worker_run_id", sa.Integer(), nullable=True))
    op.add_column("agent_approvals", sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True))
    op.add_column("agent_approvals", sa.Column("scope_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("agent_approvals", sa.Column("risk_level", sa.String(24), nullable=False, server_default="side_effect_high"))
    op.add_column("agent_approvals", sa.Column("target_env", sa.String(80), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("impact_summary", sa.Text(), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.create_index("ix_agent_approvals_task_id", "agent_approvals", ["task_id"])
    op.create_index("ix_agent_approvals_worker_run_id", "agent_approvals", ["worker_run_id"])

    # 6. api_definitions 软删除后允许同 method+path 重建或恢复
    op.drop_constraint("uq_api_def_project_method_path", "api_definitions", type_="unique")
    op.create_index(
        "uq_api_def_active_project_method_path",
        "api_definitions",
        ["project_id", "method", "path"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def _create_superagent_tables() -> None:
    op.create_table(
        "agent_teams",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("supervisor_agent_id", sa.Integer(), sa.ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("planner_agent_id", sa.Integer(), sa.ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviewer_agent_id", sa.Integer(), sa.ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("worker_agent_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("role_model_policies_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("knowledge_base_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("approval_rules_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("token_budget", sa.Integer(), nullable=False, server_default="120000"),
        sa.Column("cost_budget_usd", sa.Float(), nullable=False, server_default="5.0"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="1800"),
        sa.Column("max_nodes", sa.Integer(), nullable=False, server_default="12"),
        sa.Column("max_rework_rounds", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_id", "slug", name="uq_agent_team_project_slug"),
    )
    op.create_index("ix_agent_teams_project_id", "agent_teams", ["project_id"])
    op.create_index("ix_agent_teams_deleted_at", "agent_teams", ["deleted_at"])

    op.create_table(
        "agent_config_revisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("snapshot_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("change_note", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("resource_type", "resource_id", "version_no", name="uq_agent_cfg_rev"),
    )
    op.create_index("ix_agent_cfg_rev_project_res", "agent_config_revisions", ["project_id", "resource_type", "resource_id"])

    op.create_table(
        "superagent_tasks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("organization_id", sa.Integer(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("team_id", sa.Integer(), sa.ForeignKey("agent_teams.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("mode", sa.String(24), nullable=False, server_default="execute"),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("phase", sa.String(32), nullable=False, server_default="planning"),
        sa.Column("status_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("current_plan_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("token_budget", sa.Integer(), nullable=False, server_default="120000"),
        sa.Column("cost_budget_usd", sa.Float(), nullable=False, server_default="5.0"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="1800"),
        sa.Column("max_rework_rounds", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("rework_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("page_context_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("context_refs_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("effective_team_snapshot_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("usage_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_tasks_project_phase", "superagent_tasks", ["project_id", "phase"])
    op.create_index("ix_sa_tasks_project_creator", "superagent_tasks", ["project_id", "created_by"])
    op.create_index("ix_sa_tasks_session_id", "superagent_tasks", ["session_id"])

    op.create_table(
        "superagent_plan_revisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("nodes_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("edges_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("validation_errors_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by_role", sa.String(32), nullable=False, server_default="planner"),
        sa.Column("confirmed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("task_id", "version_no", name="uq_sa_plan_task_version"),
    )
    op.create_index("ix_sa_plan_revisions_task_id", "superagent_plan_revisions", ["task_id"])

    op.create_table(
        "superagent_worker_runs",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("node_key", sa.String(80), nullable=False),
        sa.Column("role_template", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("agent_config_id", sa.Integer(), sa.ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("phase", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("status_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("depends_on_keys", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("input_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("output_json", JSONB, nullable=True),
        sa.Column("output_schema_name", sa.String(80), nullable=False, server_default=""),
        sa.Column("model_config_id", sa.Integer(), sa.ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actual_model_name", sa.String(160), nullable=False, server_default=""),
        sa.Column("actual_provider", sa.String(64), nullable=False, server_default=""),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("token_budget", sa.Integer(), nullable=False, server_default="16000"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("usage_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("tool_calls_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_workers_task_node", "superagent_worker_runs", ["task_id", "node_key"])
    op.create_index("ix_sa_workers_job_id", "superagent_worker_runs", ["job_id"])

    op.create_table(
        "superagent_human_requests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("worker_run_id", sa.Integer(), sa.ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("approval_id", sa.Integer(), sa.ForeignKey("agent_approvals.id", ondelete="SET NULL"), nullable=True),
        sa.Column("artifact_id", sa.Integer(), nullable=True),
        sa.Column("request_type", sa.String(32), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("schema_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("payload_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("bound_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("impact_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("risk_level", sa.String(24), nullable=False, server_default="medium"),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("response_json", JSONB, nullable=True),
        sa.Column("requested_by_worker", sa.String(120), nullable=False, server_default=""),
        sa.Column("decided_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_human_req_project_status", "superagent_human_requests", ["project_id", "status"])
    op.create_index("ix_sa_human_req_task_id", "superagent_human_requests", ["task_id"])

    op.create_table(
        "superagent_artifacts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("worker_run_id", sa.Integer(), sa.ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("artifact_type", sa.String(40), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        sa.Column("current_revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("review_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("review_report_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_refs_json", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("committed_refs_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("idempotency_key", sa.String(160), unique=True, nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by_worker", sa.String(120), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_artifacts_task_type", "superagent_artifacts", ["task_id", "artifact_type"])

    op.create_table(
        "superagent_artifact_revisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("artifact_id", sa.Integer(), sa.ForeignKey("superagent_artifacts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("author_type", sa.String(24), nullable=False, server_default="worker"),
        sa.Column("author_label", sa.String(120), nullable=False, server_default=""),
        sa.Column("author_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("base_revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("diff_summary_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("is_suggestion", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("artifact_id", "revision_no", name="uq_sa_artifact_rev"),
    )
    op.create_index("ix_sa_artifact_revisions_artifact_id", "superagent_artifact_revisions", ["artifact_id"])

    op.create_table(
        "superagent_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("superagent_tasks.id", ondelete="CASCADE"), nullable=True),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=True),
        sa.Column("worker_run_id", sa.Integer(), sa.ForeignKey("superagent_worker_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("event_family", sa.String(64), nullable=False),
        sa.Column("payload_json", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("trace_id", sa.String(80), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sa_events_task_id", "superagent_events", ["task_id", "id"])
    op.create_index("ix_sa_events_session_id", "superagent_events", ["session_id", "id"])

    op.create_table(
        "script_file_revisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("local_project_id", sa.Integer(), sa.ForeignKey("local_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rel_path", sa.String(500), nullable=False),
        sa.Column("revision_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("content_sha256", sa.String(64), nullable=False, server_default=""),
        sa.Column("author_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("change_note", sa.String(300), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_script_file_rev_lookup", "script_file_revisions", ["local_project_id", "rel_path", "revision_no"])


def upgrade() -> None:
    _upgrade_existing_tables()
    _create_superagent_tables()


def downgrade() -> None:
    op.drop_table("script_file_revisions")
    op.drop_table("superagent_events")
    op.drop_table("superagent_artifact_revisions")
    op.drop_table("superagent_artifacts")
    op.drop_table("superagent_human_requests")
    op.drop_table("superagent_worker_runs")
    op.drop_table("superagent_plan_revisions")
    op.drop_table("superagent_tasks")
    op.drop_table("agent_config_revisions")
    op.drop_table("agent_teams")

    op.drop_index("uq_api_def_active_project_method_path", table_name="api_definitions")
    op.create_unique_constraint("uq_api_def_project_method_path", "api_definitions", ["project_id", "method", "path"])

    op.drop_index("ix_agent_approvals_worker_run_id", table_name="agent_approvals")
    op.drop_index("ix_agent_approvals_task_id", table_name="agent_approvals")
    for col in ("version", "impact_summary", "target_env", "risk_level", "scope_version", "job_id", "worker_run_id", "task_id"):
        op.drop_column("agent_approvals", col)

    op.drop_index("ix_agent_sessions_active_task_id", table_name="agent_sessions")
    for col in ("revision", "active_task_id", "page_context_json"):
        op.drop_column("agent_sessions", col)

    op.drop_index("ix_agent_configs_deleted_at", table_name="agent_configs")
    for col in ("deleted_at", "execution_policy_json", "knowledge_base_ids", "fallback_model_id", "role_type"):
        op.drop_column("agent_configs", col)

    for col in ("capability_probe_json", "estimated_cost_usd"):
        op.drop_column("model_configs", col)

    op.drop_index("ix_jobs_root_job_id", table_name="jobs")
    op.drop_index("ix_jobs_parent_job_id", table_name="jobs")
    for col in ("usage_json", "effective_config_json", "attempt_no", "role_name", "pause_requested", "status_reason", "phase", "root_job_id", "parent_job_id"):
        op.drop_column("jobs", col)
