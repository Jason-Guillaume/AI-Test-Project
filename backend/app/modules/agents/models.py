"""Agent、LLM 模型中心、Skill、MCP、会话与审批 ORM 模型（7 张核心表）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class ModelConfig(Base):
    """LLM 模型中心配置表（唯一模型调用入口配置，API Key Fernet 加密存储）。"""

    __tablename__ = "model_configs"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_model_config_org_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="openai_compatible")  # openai_compatible/anthropic/domestic/test_double
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    model_id: Mapped[str] = mapped_column(String(160), nullable=False)
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    masked_api_key: Mapped[str] = mapped_column(String(64), nullable=False, default="未配置")
    # 真实能力标记：不支持 Tool Calling 的模型不得用于 Agent 工具调用
    supports_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_tool_calling: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_structured_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.2)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fallback_model_id: Mapped[int | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True)
    input_price_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    output_price_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AgentConfig(Base):
    """Agent 配置表（所有预置与自定义 Agent 共享唯一 Pydantic AI Runtime）。"""

    __tablename__ = "agent_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    default_model_id: Mapped[int | None] = mapped_column(ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True)
    allowed_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    allowed_skills: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    allowed_mcp_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    max_model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    max_tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=8000)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    require_approval_for_side_effects: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AgentSkill(Base):
    """轻量文件化 Skill 注册表（按需加载 Markdown 内容，导入不自动执行脚本）。"""

    __tablename__ = "agent_skills"
    __table_args__ = (
        UniqueConstraint("project_id", "slug", name="uq_agent_skill_project_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    markdown_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    source: Mapped[str] = mapped_column(String(120), nullable=False, default="local")
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    applicable_agents: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class McpServer(Base):
    """MCP Server 接入配置表（采用官方 MCP Python SDK，工具允许列表严格管控）。"""

    __tablename__ = "mcp_servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    transport: Mapped[str] = mapped_column(String(32), nullable=False, default="streamable_http")  # stdio / streamable_http / sse
    endpoint_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    command: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    credential_id: Mapped[int | None] = mapped_column(ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True)
    allowed_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    discovered_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AgentSession(Base):
    """Agent 会话表（PostgreSQL 持久化，支持断线恢复与 Langfuse Trace 关联）。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("ix_agent_sessions_project_user", "project_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新对话")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")  # active/cancelled/archived
    loaded_skills: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)


class AgentMessage(Base):
    """Agent 会话消息与工具调用结果记录表。"""

    __tablename__ = "agent_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # user / assistant / tool / system
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_calls_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    structured_output: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AgentApproval(Base):
    """有副作用工具的人工审批表（绑定用户、项目、工具、实际参数哈希与有效期）。"""

    __tablename__ = "agent_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    operation_summary: Mapped[str] = mapped_column(String(255), nullable=False)
    actual_args: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")  # pending/approved/rejected/executed/expired
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
