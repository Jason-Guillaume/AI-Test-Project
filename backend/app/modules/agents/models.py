"""Agent、LLM 模型中心、Skill、MCP、会话、审批与工具执行审计 ORM 模型（9 张核心表）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class ModelProvider(Base):
    """LLM 模型供应商配置表（统一管理 Base URL 与加密 API Key，脱敏展示）。"""

    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_model_provider_org_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    provider_type: Mapped[str] = mapped_column(
        String(40), nullable=False, default="openai_compatible"
    )  # openai_compatible / anthropic / test_double
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    masked_api_key: Mapped[str] = mapped_column(String(64), nullable=False, default="未配置")
    extra_headers: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class ModelConfig(Base):
    """LLM / Embedding / Rerank 模型配置表（API Key Fernet 加密存储，区分真实与估算 Token）。"""

    __tablename__ = "model_configs"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_model_config_org_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_providers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str] = mapped_column(
        String(40), nullable=False, default="openai_compatible"
    )  # openai_compatible / anthropic / domestic / test_double
    model_kind: Mapped[str] = mapped_column(
        String(24), nullable=False, default="chat"
    )  # chat / embedding / rerank
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    model_id: Mapped[str] = mapped_column(String(160), nullable=False)
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    masked_api_key: Mapped[str] = mapped_column(String(64), nullable=False, default="未配置")
    # 真实能力标记：不支持 Tool Calling 的模型不得用于需要工具的 Agent
    supports_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_tool_calling: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supports_structured_output: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=32768)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.2)
    top_p: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    fallback_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    routing_tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    input_price_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    output_price_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pricing_status: Mapped[str] = mapped_column(String(24), nullable=False, default="unknown")  # known / free / unknown
    total_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_tokens_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    capability_probe_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    last_health_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AgentConfig(Base):
    """Agent 配置表（所有业务与自定义 Agent 共享唯一 Pydantic AI Runtime）。"""

    __tablename__ = "agent_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    role_type: Mapped[str] = mapped_column(String(32), nullable=False, default="worker")  # supervisor / planner / worker / reviewer
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    default_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    fallback_model_id: Mapped[int | None] = mapped_column(
        ForeignKey("model_configs.id", ondelete="SET NULL"), nullable=True
    )
    allowed_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    allowed_skills: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    allowed_mcp_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    knowledge_base_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    execution_policy_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    max_model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=8)
    max_tool_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=12)
    token_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=16000)
    output_reserve_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    require_approval_for_side_effects: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AgentSkill(Base):
    """符合 Agent Skills 开放规范的文件型 Skill 注册表（按需加载，附带脚本不自动获得执行权限）。"""

    __tablename__ = "agent_skills"
    __table_args__ = (
        UniqueConstraint("project_id", "slug", name="uq_agent_skill_project_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    markdown_content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    resources_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    source: Mapped[str] = mapped_column(String(120), nullable=False, default="local")
    tags: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    applicable_agents: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    allowed_roles: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class McpServer(Base):
    """MCP Server 接入配置表（采用官方 MCP Python SDK，默认禁止任意命令执行权限）。"""

    __tablename__ = "mcp_servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    transport: Mapped[str] = mapped_column(
        String(32), nullable=False, default="streamable_http"
    )  # stdio / streamable_http / sse
    endpoint_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    command: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    args_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    env_keys_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    credential_id: Mapped[int | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL"), nullable=True
    )
    allowed_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    disabled_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    discovered_tools: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    tool_policies_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    required_role: Mapped[str] = mapped_column(String(20), nullable=False, default="tester")
    allow_command_execution: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AgentSession(Base):
    """Agent 会话表（PostgreSQL 持久化原生 Pydantic AI 消息历史、摘要与任务状态）。"""

    __tablename__ = "agent_sessions"
    __table_args__ = (
        Index("ix_agent_sessions_project_user", "project_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_configs.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新对话")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active"
    )  # active / waiting_approval / cancelled / archived
    loaded_skills: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    context_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    task_state_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    page_context_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    pinned_context_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    active_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_message_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pydantic_messages_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    total_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage_source: Mapped[str] = mapped_column(String(20), nullable=False, default="provider")
    last_trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class AgentMessage(Base):
    """Agent 会话消息与原生工具调用/响应结构记录表。"""

    __tablename__ = "agent_messages"
    __table_args__ = (
        Index("ix_agent_messages_session_id_id", "session_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # user / assistant / tool / system
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    message_parts_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    tool_calls_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    structured_output: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    usage_source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="provider"
    )  # provider / estimated
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AgentApproval(Base):
    """有副作用工具的人工审批表（配合 Pydantic AI Deferred Tools 绑定 tool_call_id、参数哈希与有效期）。"""

    __tablename__ = "agent_approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[int] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    worker_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    tool_name: Mapped[str] = mapped_column(String(100), nullable=False)
    operation_summary: Mapped[str] = mapped_column(String(255), nullable=False)
    actual_args: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    risk_level: Mapped[str] = mapped_column(String(24), nullable=False, default="side_effect_high")
    target_env: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    impact_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending"
    )  # pending / approved / executing / executed / failed / uncertain / rejected / expired / superseded
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    execution_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    continuation_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tool_source: Mapped[str] = mapped_column(String(32), nullable=False, default="platform")
    mcp_server_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0")
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    human_request_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    operation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    claim_token: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    receipt_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class ToolExecutionLog(Base):
    """统一平台工具与 MCP 工具执行审计日志表。"""

    __tablename__ = "tool_execution_logs"
    __table_args__ = (
        Index("ix_tool_exec_logs_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    tool_source: Mapped[str] = mapped_column(String(24), nullable=False, default="platform")  # platform / mcp
    mcp_server_id: Mapped[int | None] = mapped_column(
        ForeignKey("mcp_servers.id", ondelete="SET NULL"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    args_summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="succeeded"
    )  # succeeded / failed / approval_required / denied / timeout
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    approval_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_approvals.id", ondelete="SET NULL"), nullable=True
    )
    operation_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    trace_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


# 导入工作空间扩展与闭环持久化模型，确保通过 agents.models 自动注册至 Base.metadata
from app.modules.agents.closure_models import (  # noqa: E402, F401
    SuperAgentArtifactItemCommit,
    SuperAgentBudgetReservation,
    SuperAgentFileWriteIntent,
    SuperAgentIdempotencyRecord,
    SuperAgentWorkerContinuation,
)
from app.modules.agents.workspace_models import (  # noqa: E402, F401
    AgentConfigRevision,
    AgentTeam,
    SuperAgentArtifact,
    SuperAgentArtifactRevision,
    SuperAgentEvent,
    SuperAgentHumanRequest,
    SuperAgentPlanRevision,
    SuperAgentTask,
    SuperAgentWorkerRun,
)
