"""SuperAgent 多角色团队治理、协作任务编排、人工 Inbox 与结构化产物 Pydantic v2 契约。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ─── 团队与不可变版本快照 ────────────────────────────────────────────────────


class AgentTeamCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=100)
    description: str = ""
    supervisor_agent_id: int | None = None
    planner_agent_id: int | None = None
    reviewer_agent_id: int | None = None
    worker_agent_ids: list[int] = Field(default_factory=list)
    role_model_policies_json: dict[str, Any] = Field(default_factory=dict)
    knowledge_base_ids: list[int] = Field(default_factory=list)
    approval_rules_json: dict[str, Any] = Field(default_factory=dict)
    max_concurrency: int = Field(default=3, ge=1, le=16)
    token_budget: int = Field(default=120000, ge=1024, le=2000000)
    cost_budget_usd: float = Field(default=5.0, ge=0.0, le=1000.0)
    timeout_seconds: int = Field(default=1800, ge=10, le=86400)
    max_nodes: int = Field(default=12, ge=1, le=50)
    max_rework_rounds: int = Field(default=2, ge=0, le=5)
    enabled: bool = True
    is_default: bool = False


class AgentTeamUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    supervisor_agent_id: int | None = None
    planner_agent_id: int | None = None
    reviewer_agent_id: int | None = None
    worker_agent_ids: list[int] | None = None
    role_model_policies_json: dict[str, Any] | None = None
    knowledge_base_ids: list[int] | None = None
    approval_rules_json: dict[str, Any] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=16)
    token_budget: int | None = Field(default=None, ge=1024, le=2000000)
    cost_budget_usd: float | None = Field(default=None, ge=0.0, le=1000.0)
    timeout_seconds: int | None = Field(default=None, ge=10, le=86400)
    max_nodes: int | None = Field(default=None, ge=1, le=50)
    max_rework_rounds: int | None = Field(default=None, ge=0, le=5)
    enabled: bool | None = None
    is_default: bool | None = None
    change_note: str = ""


class AgentTeamOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    slug: str
    description: str
    supervisor_agent_id: int | None = None
    planner_agent_id: int | None = None
    reviewer_agent_id: int | None = None
    worker_agent_ids: list[int]
    role_model_policies_json: dict[str, Any]
    knowledge_base_ids: list[int]
    approval_rules_json: dict[str, Any]
    max_concurrency: int
    token_budget: int
    cost_budget_usd: float
    timeout_seconds: int
    max_nodes: int
    max_rework_rounds: int
    version: int
    enabled: bool
    is_default: bool
    created_at: datetime
    updated_at: datetime


class ConfigRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    resource_type: str
    resource_id: int
    version_no: int
    snapshot_json: dict[str, Any]
    change_note: str
    created_by: int | None = None
    created_at: datetime


class CopyResourceRequest(BaseModel):
    name: str | None = Field(default=None, max_length=160)


class ToggleRequest(BaseModel):
    enabled: bool


class PublishRevisionRequest(BaseModel):
    change_note: str = Field(default="", max_length=300)


class AgentDebugRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    model_id: int | None = None
    load_skill_slugs: list[str] = Field(default_factory=list)


class ToolDebugRequest(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)


# ─── SuperAgent 任务、计划与 Worker ──────────────────────────────────────────


class SuperAgentTaskCreate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    goal: str = Field(..., min_length=1, max_length=4000)
    mode: Literal["auto", "direct", "execute", "plan_first"] = "execute"
    idempotency_key: str | None = Field(default=None, max_length=80)
    team_id: int | None = None
    role_model_ids: dict[Literal["supervisor", "planner", "worker", "reviewer"], int] = Field(default_factory=dict)
    session_id: int | None = None
    page_context: dict[str, Any] | None = None
    nodes: list[dict[str, Any]] | None = None
    edges: list[dict[str, Any]] | None = None
    max_concurrency: int | None = Field(default=None, ge=1, le=16)
    token_budget: int | None = Field(default=None, ge=1024, le=2000000)
    cost_budget_usd: float | None = Field(default=None, ge=0.0, le=1000.0)
    timeout_seconds: int | None = Field(default=None, ge=10, le=86400)


class SuperAgentTaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    organization_id: int
    project_id: int
    session_id: int
    parent_job_id: int | None = None
    team_id: int | None = None
    created_by: int
    title: str
    goal: str
    mode: str
    status: str
    phase: str
    status_reason: str
    current_plan_version: int
    max_concurrency: int
    token_budget: int
    cost_budget_usd: float
    timeout_seconds: int
    max_rework_rounds: int
    rework_count: int
    page_context_json: dict[str, Any]
    context_refs_json: list[Any]
    effective_team_snapshot_json: dict[str, Any]
    usage_json: dict[str, Any]
    version: int
    created_at: datetime
    updated_at: datetime


class PlanRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    task_id: int
    project_id: int
    version_no: int
    goal: str
    status: str
    nodes_json: list[Any]
    edges_json: list[Any]
    validation_errors_json: list[Any]
    created_by_role: str
    confirmed_by: int | None = None
    confirmed_at: datetime | None = None
    created_at: datetime


class WorkerRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    task_id: int
    project_id: int
    plan_version: int
    node_key: str
    role_template: str
    title: str
    job_id: int | None = None
    status: str
    phase: str
    status_reason: str
    depends_on_keys: list[str]
    input_json: dict[str, Any]
    output_json: dict[str, Any] | None = None
    model_config_id: int | None = None
    actual_model_name: str
    actual_provider: str
    attempt_no: int
    max_retries: int
    usage_json: dict[str, Any]
    tool_calls_count: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class TaskChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    page_context: dict[str, Any] | None = None


class PlanConfirmRequest(BaseModel):
    plan_version: int | None = None
    nodes: list[dict[str, Any]] | None = None
    edges: list[dict[str, Any]] | None = None


class PlanReviseRequest(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)
    goal: str | None = None
    nodes: list[dict[str, Any]] = Field(..., min_length=1)
    edges: list[dict[str, Any]] | None = None


# ─── 人工 Inbox 与结构化产物 ─────────────────────────────────────────────────


class HumanRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)
    id: int
    project_id: int
    task_id: int
    worker_run_id: int | None = None
    approval_id: int | None = None
    artifact_id: int | None = None
    request_type: str
    title: str
    prompt: str
    request_schema: dict[str, Any] = Field(
        default_factory=dict, validation_alias="schema_json", serialization_alias="schema_json"
    )
    payload_json: dict[str, Any]
    bound_revision: int
    impact_summary: str
    risk_level: str
    status: str
    response_json: dict[str, Any] | None = None
    requested_by_worker: str
    decided_by: int | None = None
    decided_at: datetime | None = None
    created_at: datetime


class HumanRequestRespond(BaseModel):
    decision: Literal["approve", "approved", "reject", "rejected", "submit", "submitted"] = "approve"
    response_json: dict[str, Any] | None = None
    comment: str = ""


class SuperAgentArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    task_id: int
    worker_run_id: int | None = None
    artifact_type: str
    title: str
    status: str
    current_revision: int
    review_status: str
    review_report_json: dict[str, Any]
    source_refs_json: list[Any]
    committed_refs_json: dict[str, Any]
    version: int
    created_by_worker: str
    created_at: datetime
    updated_at: datetime


class ArtifactRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    artifact_id: int
    project_id: int
    revision_no: int
    author_type: str
    author_label: str
    author_user_id: int | None = None
    base_revision: int
    content_json: dict[str, Any]
    diff_summary_json: dict[str, Any]
    is_suggestion: bool
    created_at: datetime


class ArtifactHumanEditRequest(BaseModel):
    expected_version: int = Field(..., ge=1)
    content_json: dict[str, Any]
    change_note: str = ""


class ArtifactSuggestionRequest(BaseModel):
    base_revision: int = Field(..., ge=1)
    content_json: dict[str, Any]
    author_type: Literal["worker", "reviewer"] = "worker"
    author_label: str = "AI Worker"


class ArtifactSelectiveApplyRequest(BaseModel):
    source_revision: int = Field(..., ge=1)
    expected_version: int = Field(..., ge=1)
    accepted_item_ids: list[str] | None = None
    rejected_item_ids: list[str] | None = None
    accepted_fields: list[str] | None = None


class ArtifactRollbackRequest(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class ArtifactReworkRequest(BaseModel):
    feedback: str = Field(..., min_length=1, max_length=2000)


class ArtifactCommitRequest(BaseModel):
    approved_revision: int = Field(..., ge=1)
    selected_item_ids: list[str] | None = None
    target_expected_versions: dict[str, Any] = Field(default_factory=dict)
    extra_options: dict[str, Any] = Field(default_factory=dict)


# ─── 服务端分页与会话轮次取消响应契约 ─────────────────────────────────────────


class SuperAgentTaskPageOut(BaseModel):
    """SuperAgent 任务服务端分页响应。"""

    items: list[SuperAgentTaskOut]
    total: int
    page: int
    page_size: int


class ConversationPageOut(BaseModel):
    """SuperAgent 历史对话服务端分页响应。"""

    items: list[dict[str, Any]]
    total: int
    page: int
    page_size: int


class ConversationTurnCancelOut(BaseModel):
    """停止回复（取消当前会话轮次）响应。"""

    client_message_id: str
    session_id: int
    phase: str
    cancelled: bool
    already_completed: bool = False
    user_message_id: int | None = None
    assistant_message_id: int | None = None
    task_id: int | None = None
    task_phase: str | None = None
    task_created: bool = False
    reply: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    result: dict[str, Any] | None = None
