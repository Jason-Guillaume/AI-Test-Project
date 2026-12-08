"""Agent 运行时、模型中心、Skill、Tool、MCP、会话与审批 Pydantic v2 契约定义。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ─── 模型供应商与模型管理中心 ────────────────────────────────────────────────


class _MaskedSecretView:
    """只读脱敏视图，防止任何 ORM 密钥密文进入序列化模型。"""

    def __init__(self, obj: Any) -> None:
        self._obj = obj
        self.has_api_key = bool(getattr(obj, "encrypted_api_key", ""))
        self.api_key_masked = str(getattr(obj, "masked_api_key", "") or "未配置")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._obj, name)


def _attach_masked_secret_state(data: Any) -> Any:
    if isinstance(data, dict):
        out = {k: v for k, v in data.items() if k != "encrypted_api_key"}
        masked = str(out.get("masked_api_key") or out.get("api_key_masked") or "未配置")
        if "has_api_key" not in out:
            out["has_api_key"] = bool(data.get("encrypted_api_key")) or masked not in ("", "未配置")
        out.setdefault("masked_api_key", masked)
        out.setdefault("api_key_masked", masked)
        return out
    if hasattr(data, "has_api_key") and hasattr(data, "api_key_masked"):
        return data
    return _MaskedSecretView(data)


class ModelProviderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    provider_type: Literal["openai_compatible", "anthropic", "tei", "test_double"] = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    extra_headers: dict[str, str] = Field(default_factory=dict)
    is_active: bool = True


class ModelProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    extra_headers: dict[str, str] | None = None
    is_active: bool | None = None


class ModelProviderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    organization_id: int
    name: str
    provider_type: str
    base_url: str
    masked_api_key: str
    has_api_key: bool = False
    api_key_masked: str = "未配置"
    extra_headers: dict[str, Any]
    is_active: bool
    last_tested_at: datetime | None = None
    last_test_status: str
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _inject_secret_state(cls, data: Any) -> Any:
        return _attach_masked_secret_state(data)


class ModelConfigCreate(BaseModel):
    provider_id: int | None = None
    name: str = Field(..., min_length=1, max_length=120)
    provider: Literal["openai_compatible", "anthropic", "domestic", "tei", "test_double"] = "openai_compatible"
    model_kind: Literal["chat", "embedding", "rerank"] = "chat"
    base_url: str = ""
    model_id: str = Field(..., min_length=1, max_length=160)
    api_key: str = ""
    supports_streaming: bool = True
    supports_tool_calling: bool = True
    supports_structured_output: bool = True
    context_window: int = Field(default=32768, ge=1024, le=2000000)
    max_output_tokens: int = Field(default=4096, ge=128, le=200000)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=1.0, ge=0.0, le=1.0)
    max_tokens: int = Field(default=2048, ge=128, le=200000)
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    max_retries: int = Field(default=1, ge=0, le=5)
    fallback_model_id: int | None = None
    routing_tags: list[str] = Field(default_factory=list)
    input_price_per_1k: float = Field(default=0.0, ge=0.0)
    output_price_per_1k: float = Field(default=0.0, ge=0.0)
    is_default: bool = False
    is_active: bool = True


class ModelConfigUpdate(BaseModel):
    provider_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    model_kind: Literal["chat", "embedding", "rerank"] | None = None
    base_url: str | None = None
    model_id: str | None = Field(default=None, min_length=1, max_length=160)
    api_key: str | None = None
    clear_api_key: bool = False
    supports_streaming: bool | None = None
    supports_tool_calling: bool | None = None
    supports_structured_output: bool | None = None
    context_window: int | None = Field(default=None, ge=1024, le=2000000)
    max_output_tokens: int | None = Field(default=None, ge=128, le=200000)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, ge=0.0, le=1.0)
    max_tokens: int | None = Field(default=None, ge=128, le=200000)
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    max_retries: int | None = Field(default=None, ge=0, le=5)
    fallback_model_id: int | None = None
    routing_tags: list[str] | None = None
    input_price_per_1k: float | None = Field(default=None, ge=0.0)
    output_price_per_1k: float | None = Field(default=None, ge=0.0)
    is_default: bool | None = None
    is_active: bool | None = None


class ModelConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    organization_id: int
    provider_id: int | None = None
    name: str
    provider: str
    model_kind: str
    base_url: str
    model_id: str
    masked_api_key: str
    has_api_key: bool = False
    api_key_masked: str = "未配置"
    supports_streaming: bool
    supports_tool_calling: bool
    supports_structured_output: bool
    context_window: int
    max_output_tokens: int
    temperature: float
    top_p: float
    max_tokens: int
    timeout_seconds: int
    max_retries: int
    fallback_model_id: int | None = None
    routing_tags: list[str]
    input_price_per_1k: float
    output_price_per_1k: float
    total_input_tokens: int
    total_output_tokens: int
    total_tokens_used: int
    estimated_tokens_used: int
    total_cost_usd: float
    estimated_cost_usd: float = 0.0
    capability_probe_json: dict[str, Any] = Field(default_factory=dict)
    last_health_status: str
    last_tested_at: datetime | None = None
    is_default: bool
    is_active: bool
    created_at: datetime

    @model_validator(mode="before")
    @classmethod
    def _inject_secret_state(cls, data: Any) -> Any:
        return _attach_masked_secret_state(data)


class ModelKeyRotateRequest(BaseModel):
    """写后即掩码的模型/供应商 API Key 轮换请求。"""

    api_key: str = Field(..., min_length=1, max_length=2000)


class ModelProbeRequest(BaseModel):
    """分项能力探针请求。"""

    probe_mode: Literal["connectivity", "streaming", "tool_calling", "structured_output", "all"] = "all"


# ─── Agent 配置 ──────────────────────────────────────────────────────────────


class AgentConfigCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: str = Field(..., min_length=1, max_length=80)
    role_type: Literal["supervisor", "planner", "worker", "reviewer"] = "worker"
    version: str = Field(default="1.0.0", max_length=32)
    description: str = ""
    system_prompt: str = ""
    default_model_id: int | None = None
    fallback_model_id: int | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    allowed_skills: list[str] = Field(default_factory=list)
    allowed_mcp_ids: list[int] = Field(default_factory=list)
    knowledge_base_ids: list[int] = Field(default_factory=list)
    execution_policy_json: dict[str, Any] = Field(default_factory=dict)
    max_model_calls: int = Field(default=8, ge=1, le=50)
    max_tool_calls: int = Field(default=12, ge=1, le=100)
    token_budget: int = Field(default=16000, ge=1024, le=1000000)
    output_reserve_tokens: int = Field(default=2048, ge=128, le=100000)
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    require_approval_for_side_effects: bool = True
    enabled: bool = True


class AgentConfigUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role_type: Literal["supervisor", "planner", "worker", "reviewer"] | None = None
    version: str | None = Field(default=None, max_length=32)
    description: str | None = None
    system_prompt: str | None = None
    default_model_id: int | None = None
    fallback_model_id: int | None = None
    allowed_tools: list[str] | None = None
    allowed_skills: list[str] | None = None
    allowed_mcp_ids: list[int] | None = None
    knowledge_base_ids: list[int] | None = None
    execution_policy_json: dict[str, Any] | None = None
    max_model_calls: int | None = Field(default=None, ge=1, le=50)
    max_tool_calls: int | None = Field(default=None, ge=1, le=100)
    token_budget: int | None = Field(default=None, ge=1024, le=1000000)
    output_reserve_tokens: int | None = Field(default=None, ge=128, le=100000)
    timeout_seconds: int | None = Field(default=None, ge=5, le=600)
    require_approval_for_side_effects: bool | None = None
    enabled: bool | None = None


class AgentConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    slug: str
    role_type: str = "worker"
    version: str
    description: str
    system_prompt: str
    default_model_id: int | None = None
    fallback_model_id: int | None = None
    allowed_tools: list[str]
    allowed_skills: list[str]
    allowed_mcp_ids: list[int]
    knowledge_base_ids: list[int] = Field(default_factory=list)
    execution_policy_json: dict[str, Any] = Field(default_factory=dict)
    max_model_calls: int
    max_tool_calls: int
    token_budget: int
    output_reserve_tokens: int
    timeout_seconds: int
    require_approval_for_side_effects: bool
    enabled: bool


# ─── Skill 管理 ──────────────────────────────────────────────────────────────


class AgentSkillCreate(BaseModel):
    slug: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=160)
    description: str = ""
    markdown_content: str = ""
    resources_json: dict[str, Any] = Field(default_factory=dict)
    version: str = Field(default="1.0.0", max_length=32)
    source: str = "custom"
    tags: list[str] = Field(default_factory=list)
    applicable_agents: list[str] = Field(default_factory=list)
    allowed_roles: list[str] = Field(default_factory=lambda: ["viewer", "tester", "owner"])
    enabled: bool = True


class AgentSkillUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    markdown_content: str | None = None
    resources_json: dict[str, Any] | None = None
    version: str | None = Field(default=None, max_length=32)
    tags: list[str] | None = None
    applicable_agents: list[str] | None = None
    allowed_roles: list[str] | None = None
    enabled: bool | None = None


class AgentSkillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    slug: str
    name: str
    description: str
    markdown_content: str
    resources_json: dict[str, Any]
    version: str
    source: str
    tags: list[str]
    applicable_agents: list[str]
    allowed_roles: list[str]
    enabled: bool


# ─── MCP 管理 ────────────────────────────────────────────────────────────────


class McpServerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    transport: Literal["stdio", "streamable_http", "sse"] = "streamable_http"
    endpoint_url: str = ""
    command: str = ""
    args_json: list[str] = Field(default_factory=list)
    env_keys_json: list[str] = Field(default_factory=list)
    credential_id: int | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    disabled_tools: list[str] = Field(default_factory=list)
    required_role: Literal["viewer", "tester", "owner"] = "tester"
    allow_command_execution: bool = False
    timeout_seconds: int = Field(default=30, ge=3, le=300)
    enabled: bool = True


class McpServerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    transport: Literal["stdio", "streamable_http", "sse"] | None = None
    endpoint_url: str | None = None
    command: str | None = None
    args_json: list[str] | None = None
    env_keys_json: list[str] | None = None
    credential_id: int | None = None
    allowed_tools: list[str] | None = None
    disabled_tools: list[str] | None = None
    tool_policies_json: dict[str, Any] | None = None
    required_role: Literal["viewer", "tester", "owner"] | None = None
    allow_command_execution: bool | None = None
    timeout_seconds: int | None = Field(default=None, ge=3, le=300)
    enabled: bool | None = None


class McpToolToggleRequest(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=120)
    enabled: bool


class McpToolDebugRequest(BaseModel):
    """Schema 驱动的受控 MCP 工具调试请求。"""

    arguments: dict[str, Any] = Field(default_factory=dict)
    approval_id: int | None = None
    confirm_side_effect: bool = False
    validate_only: bool = False


class McpServerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    transport: str
    endpoint_url: str
    command: str
    args_json: list[str]
    env_keys_json: list[str] = Field(default_factory=list)
    credential_id: int | None = None
    allowed_tools: list[str]
    disabled_tools: list[str]
    discovered_tools: list[Any]
    tool_policies_json: dict[str, Any] = Field(default_factory=dict)
    required_role: str
    allow_command_execution: bool
    timeout_seconds: int
    enabled: bool
    last_connected_at: datetime | None = None
    last_error: str


# ─── 会话、消息、审批与工具审计（拆分至 session_schemas 并向后兼容导出） ───

from app.modules.agents.session_schemas import (  # noqa: E402, F401
    ApprovalDecisionRequest,
    ApprovalOut,
    ApprovalReapplyRequest,
    CaseGenCommitRequest,
    CaseGenDraftRequest,
    ChatTurnRequest,
    MessageOut,
    PaginatedMessagesOut,
    SessionCreate,
    SessionOut,
    ToolExecutionLogOut,
)
