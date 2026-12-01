"""Agent 运行时与 AI 能力治理表结构升级（供应商、上下文持久化、Skill 资源、MCP 治理、审批恢复与工具审计日志）

Revision ID: 0004_agent_runtime_governance
Revises: 0003_p4_p5_ai
Create Date: 2026-12-01 13:25:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_agent_runtime_governance"
down_revision: Union[str, Sequence[str], None] = "0004_knowledge_pgvector_hybrid"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. 新增模型供应商表
    op.create_table(
        "model_providers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("provider_type", sa.String(length=40), nullable=False, server_default="openai_compatible"),
        sa.Column("base_url", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("encrypted_api_key", sa.Text(), nullable=False, server_default=""),
        sa.Column("masked_api_key", sa.String(length=64), nullable=False, server_default="未配置"),
        sa.Column("extra_headers", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_model_provider_org_name"),
    )
    op.create_index(op.f("ix_model_providers_organization_id"), "model_providers", ["organization_id"], unique=False)

    # 2. 扩展 model_configs 表
    op.add_column("model_configs", sa.Column("provider_id", sa.Integer(), nullable=True))
    op.add_column("model_configs", sa.Column("model_kind", sa.String(length=24), nullable=False, server_default="chat"))
    op.add_column("model_configs", sa.Column("context_window", sa.Integer(), nullable=False, server_default="32768"))
    op.add_column("model_configs", sa.Column("max_output_tokens", sa.Integer(), nullable=False, server_default="4096"))
    op.add_column("model_configs", sa.Column("top_p", sa.Float(), nullable=False, server_default="1.0"))
    op.add_column(
        "model_configs",
        sa.Column("routing_tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("model_configs", sa.Column("total_input_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("model_configs", sa.Column("total_output_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(
        "model_configs", sa.Column("estimated_tokens_used", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "model_configs", sa.Column("last_health_status", sa.String(length=32), nullable=False, server_default="unknown")
    )
    op.add_column("model_configs", sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_model_configs_provider_id"), "model_configs", ["provider_id"], unique=False)
    op.create_foreign_key(
        "fk_model_configs_provider_id",
        "model_configs",
        "model_providers",
        ["provider_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 3. 扩展 agent_configs 表
    op.add_column("agent_configs", sa.Column("version", sa.String(length=32), nullable=False, server_default="1.0.0"))
    op.add_column(
        "agent_configs", sa.Column("output_reserve_tokens", sa.Integer(), nullable=False, server_default="2048")
    )

    # 4. 扩展 agent_skills 表
    op.add_column(
        "agent_skills",
        sa.Column("resources_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
    )
    op.add_column(
        "agent_skills",
        sa.Column("allowed_roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )

    # 5. 扩展 mcp_servers 表
    op.add_column(
        "mcp_servers",
        sa.Column("args_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column(
        "mcp_servers",
        sa.Column("env_keys_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column(
        "mcp_servers",
        sa.Column("disabled_tools", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column(
        "mcp_servers", sa.Column("required_role", sa.String(length=20), nullable=False, server_default="tester")
    )
    op.add_column(
        "mcp_servers",
        sa.Column("allow_command_execution", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("mcp_servers", sa.Column("last_error", sa.Text(), nullable=False, server_default=""))

    # 6. 扩展 agent_sessions 表
    op.add_column("agent_sessions", sa.Column("context_summary", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "agent_sessions",
        sa.Column("task_state_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
    )
    op.add_column(
        "agent_sessions",
        sa.Column(
            "pydantic_messages_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"
        ),
    )
    op.add_column(
        "agent_sessions", sa.Column("total_input_tokens", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "agent_sessions", sa.Column("total_output_tokens", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "agent_sessions", sa.Column("usage_source", sa.String(length=20), nullable=False, server_default="provider")
    )

    # 7. 扩展 agent_messages 表
    op.add_column(
        "agent_messages",
        sa.Column("message_parts_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("agent_messages", sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("agent_messages", sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(
        "agent_messages", sa.Column("usage_source", sa.String(length=20), nullable=False, server_default="provider")
    )

    # 8. 扩展 agent_approvals 表
    op.add_column("agent_approvals", sa.Column("tool_call_id", sa.String(length=120), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("decision_note", sa.Text(), nullable=False, server_default=""))
    op.add_column("agent_approvals", sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True))

    # 9. 新增工具执行审计日志表
    op.create_table(
        "tool_execution_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("tool_source", sa.String(length=24), nullable=False, server_default="platform"),
        sa.Column("mcp_server_id", sa.Integer(), nullable=True),
        sa.Column("tool_name", sa.String(length=120), nullable=False),
        sa.Column("args_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="succeeded"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("approval_id", sa.Integer(), nullable=True),
        sa.Column("trace_id", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["approval_id"], ["agent_approvals.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["mcp_server_id"], ["mcp_servers.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_tool_execution_logs_project_id"), "tool_execution_logs", ["project_id"], unique=False)
    op.create_index(op.f("ix_tool_execution_logs_session_id"), "tool_execution_logs", ["session_id"], unique=False)
    op.create_index(op.f("ix_tool_execution_logs_tool_name"), "tool_execution_logs", ["tool_name"], unique=False)
    op.create_index(
        "ix_tool_exec_logs_project_created", "tool_execution_logs", ["project_id", "created_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_tool_exec_logs_project_created", table_name="tool_execution_logs")
    op.drop_index(op.f("ix_tool_execution_logs_tool_name"), table_name="tool_execution_logs")
    op.drop_index(op.f("ix_tool_execution_logs_session_id"), table_name="tool_execution_logs")
    op.drop_index(op.f("ix_tool_execution_logs_project_id"), table_name="tool_execution_logs")
    op.drop_table("tool_execution_logs")

    op.drop_column("agent_approvals", "consumed_at")
    op.drop_column("agent_approvals", "decision_note")
    op.drop_column("agent_approvals", "tool_call_id")

    op.drop_column("agent_messages", "usage_source")
    op.drop_column("agent_messages", "output_tokens")
    op.drop_column("agent_messages", "input_tokens")
    op.drop_column("agent_messages", "message_parts_json")

    op.drop_column("agent_sessions", "usage_source")
    op.drop_column("agent_sessions", "total_output_tokens")
    op.drop_column("agent_sessions", "total_input_tokens")
    op.drop_column("agent_sessions", "pydantic_messages_json")
    op.drop_column("agent_sessions", "task_state_json")
    op.drop_column("agent_sessions", "context_summary")

    op.drop_column("mcp_servers", "last_error")
    op.drop_column("mcp_servers", "allow_command_execution")
    op.drop_column("mcp_servers", "required_role")
    op.drop_column("mcp_servers", "disabled_tools")
    op.drop_column("mcp_servers", "env_keys_json")
    op.drop_column("mcp_servers", "args_json")

    op.drop_column("agent_skills", "allowed_roles")
    op.drop_column("agent_skills", "resources_json")

    op.drop_column("agent_configs", "output_reserve_tokens")
    op.drop_column("agent_configs", "version")

    op.drop_constraint("fk_model_configs_provider_id", "model_configs", type_="foreignkey")
    op.drop_index(op.f("ix_model_configs_provider_id"), table_name="model_configs")
    op.drop_column("model_configs", "last_tested_at")
    op.drop_column("model_configs", "last_health_status")
    op.drop_column("model_configs", "estimated_tokens_used")
    op.drop_column("model_configs", "total_output_tokens")
    op.drop_column("model_configs", "total_input_tokens")
    op.drop_column("model_configs", "routing_tags")
    op.drop_column("model_configs", "top_p")
    op.drop_column("model_configs", "max_output_tokens")
    op.drop_column("model_configs", "context_window")
    op.drop_column("model_configs", "model_kind")
    op.drop_column("model_configs", "provider_id")

    op.drop_index(op.f("ix_model_providers_organization_id"), table_name="model_providers")
    op.drop_table("model_providers")
