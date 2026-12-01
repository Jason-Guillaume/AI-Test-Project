"""Agent 会话、消息、审批、工具审计与用例生成相关 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SessionCreate(BaseModel):
    agent_id: int | None = None
    title: str = "新对话"


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    agent_id: int | None = None
    title: str
    status: str
    loaded_skills: list[str]
    context_summary: str
    task_state_json: dict[str, Any]
    total_input_tokens: int
    total_output_tokens: int
    total_tokens: int
    usage_source: str
    last_trace_id: str
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    role: str
    content: str
    message_parts_json: list[Any]
    tool_calls_json: list[Any]
    structured_output: dict[str, Any] | None = None
    job_id: int | None = None
    trace_id: str
    input_tokens: int
    output_tokens: int
    token_count: int
    usage_source: str
    created_at: datetime


class PaginatedMessagesOut(BaseModel):
    items: list[MessageOut]
    total: int
    page: int
    page_size: int


class ChatTurnRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=16000)
    model_id: int | None = None
    routing_tag: str | None = None
    load_skill_slugs: list[str] = Field(default_factory=list)
    structured_output_schema: Literal["none", "test_points", "test_cases", "defect_analysis"] = "none"
    submit_as_job: bool = False


class ApprovalDecisionRequest(BaseModel):
    approve: bool = True
    override_args: dict[str, Any] | None = None
    decision_note: str = ""
    resume_session: bool = False


class ApprovalReapplyRequest(BaseModel):
    actual_args: dict[str, Any] | None = None
    expires_minutes: int = Field(default=30, ge=1, le=240)


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    session_id: int
    tool_call_id: str
    tool_name: str
    operation_summary: str
    actual_args: dict[str, Any]
    args_hash: str
    status: str
    expires_at: datetime
    decided_by: int | None = None
    decided_at: datetime | None = None
    decision_note: str
    execution_result: dict[str, Any] | None = None
    consumed_at: datetime | None = None
    created_at: datetime


class ToolExecutionLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    session_id: int | None = None
    tool_source: str
    mcp_server_id: int | None = None
    tool_name: str
    args_summary: dict[str, Any]
    status: str
    duration_ms: int
    error_message: str
    approval_id: int | None = None
    trace_id: str
    created_at: datetime


class CaseGenDraftRequest(BaseModel):
    requirement_text: str = Field(..., min_length=2)
    api_definition_id: int | None = None


class CaseGenCommitRequest(BaseModel):
    suite_id: int | None = None
    approved_cases: list[dict[str, Any]] = Field(..., min_length=1)
