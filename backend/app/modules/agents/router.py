"""Agent、LLM 模型中心、Tool、Skill、MCP、SSE 会话、审批与用例生成闭环 REST API 路由。"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentMessage,
    AgentSession,
    AgentSkill,
    McpServer,
    ModelConfig,
)
from app.modules.agents.runtime import run_agent_turn
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.tools import PLATFORM_TOOLS

router = APIRouter(tags=["agents"])


# ─── Schemas ──────────────────────────────────────────────────────────────────

class ModelConfigCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    provider: Literal["openai_compatible", "anthropic", "domestic", "test_double"] = "openai_compatible"
    base_url: str = ""
    model_id: str = Field(..., min_length=1, max_length=160)
    api_key: str = ""
    supports_streaming: bool = True
    supports_tool_calling: bool = True
    supports_structured_output: bool = True
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_seconds: int = 60
    max_retries: int = 1
    input_price_per_1k: float = 0.0
    output_price_per_1k: float = 0.0
    is_default: bool = False


class ModelConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    organization_id: int
    name: str
    provider: str
    base_url: str
    model_id: str
    masked_api_key: str
    supports_streaming: bool
    supports_tool_calling: bool
    supports_structured_output: bool
    temperature: float
    max_tokens: int
    total_tokens_used: int
    total_cost_usd: float
    is_default: bool
    is_active: bool
    created_at: datetime


class AgentConfigOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    slug: str
    description: str
    default_model_id: int | None = None
    allowed_tools: list[str]
    allowed_skills: list[str]
    max_model_calls: int
    max_tool_calls: int
    token_budget: int
    require_approval_for_side_effects: bool
    enabled: bool


class AgentSkillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    slug: str
    name: str
    description: str
    markdown_content: str
    version: str
    source: str
    tags: list[str]
    enabled: bool


class McpServerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    transport: Literal["stdio", "streamable_http", "sse"] = "streamable_http"
    endpoint_url: str = ""
    command: str = ""
    allowed_tools: list[str] = Field(default_factory=list)
    timeout_seconds: int = 30


class McpServerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    transport: str
    endpoint_url: str
    allowed_tools: list[str]
    discovered_tools: list[Any]
    enabled: bool
    last_connected_at: datetime | None = None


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
    total_tokens: int
    last_trace_id: str
    created_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    role: str
    content: str
    tool_calls_json: list[Any]
    structured_output: dict[str, Any] | None = None
    trace_id: str
    token_count: int
    created_at: datetime


class ChatTurnRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    model_id: int | None = None
    load_skill_slugs: list[str] = Field(default_factory=list)


class ApprovalDecisionRequest(BaseModel):
    approve: bool = True
    override_args: dict[str, Any] | None = None


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    session_id: int
    tool_name: str
    operation_summary: str
    actual_args: dict[str, Any]
    args_hash: str
    status: str
    expires_at: datetime
    execution_result: dict[str, Any] | None = None
    created_at: datetime


class CaseGenDraftRequest(BaseModel):
    requirement_text: str = Field(..., min_length=2)
    api_definition_id: int | None = None


class CaseGenCommitRequest(BaseModel):
    suite_id: int | None = None
    approved_cases: list[dict[str, Any]] = Field(..., min_length=1)


# ─── LLM 模型中心 ─────────────────────────────────────────────────────────────

@router.get("/organizations/{organization_id}/models", response_model=list[ModelConfigOut])
def list_models(organization_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[ModelConfigOut]:
    return [ModelConfigOut.model_validate(m) for m in AgentPlatformService.list_models(db, auth, organization_id)]


@router.post("/organizations/{organization_id}/models", response_model=ModelConfigOut, status_code=status.HTTP_201_CREATED)
def create_model(organization_id: int, body: ModelConfigCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> ModelConfigOut:
    return ModelConfigOut.model_validate(AgentPlatformService.create_model(db, auth, organization_id, body.model_dump()))


@router.post("/organizations/{organization_id}/models/{model_id}/test")
def test_model(organization_id: int, model_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    return AgentPlatformService.test_model_connectivity(db, auth, organization_id, model_id)


# ─── Agent / Tool / Skill / MCP ──────────────────────────────────────────────

@router.get("/projects/{project_id}/agents", response_model=list[AgentConfigOut])
def list_agents(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[AgentConfigOut]:
    return [AgentConfigOut.model_validate(a) for a in AgentPlatformService.list_agents(db, auth, project_id)]


@router.get("/projects/{project_id}/tools")
def list_tools(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return [
        {
            "name": t.name,
            "description": t.description,
            "json_schema": t.json_schema,
            "permission": t.permission,
            "risk_level": t.risk_level,
            "has_side_effects": t.has_side_effects,
            "requires_approval": t.requires_approval,
            "timeout_seconds": t.timeout_seconds,
        }
        for t in PLATFORM_TOOLS.values()
    ]


@router.get("/projects/{project_id}/skills", response_model=list[AgentSkillOut])
def list_skills(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in AgentPlatformService.list_skills(db, auth, project_id)]


@router.post("/projects/{project_id}/skills/import-local", response_model=list[AgentSkillOut])
def import_local_skills(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in AgentPlatformService.import_local_skills(db, auth, project_id)]


@router.get("/projects/{project_id}/mcp-servers", response_model=list[McpServerOut])
def list_mcp_servers(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[McpServerOut]:
    return [McpServerOut.model_validate(s) for s in AgentPlatformService.list_mcp_servers(db, auth, project_id)]


@router.post("/projects/{project_id}/mcp-servers", response_model=McpServerOut, status_code=status.HTTP_201_CREATED)
def create_mcp_server(project_id: int, body: McpServerCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> McpServerOut:
    return McpServerOut.model_validate(AgentPlatformService.create_mcp_server(db, auth, project_id, body.model_dump()))


@router.post("/projects/{project_id}/mcp-servers/{server_id}/discover")
def discover_mcp(project_id: int, server_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    return AgentPlatformService.discover_mcp_tools(db, auth, project_id, server_id)


# ─── 会话、SSE 流式对话与审批 ────────────────────────────────────────────────

@router.get("/projects/{project_id}/agent-sessions", response_model=list[SessionOut])
def list_sessions(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[SessionOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows = db.scalars(
        select(AgentSession).where(AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id).order_by(AgentSession.id.desc())
    ).all()
    return [SessionOut.model_validate(s) for s in rows]


@router.post("/projects/{project_id}/agent-sessions", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
def create_session(project_id: int, body: SessionCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    agent_id = body.agent_id or (agents[0].id if agents else None)
    sess = AgentSession(project_id=project_id, user_id=auth.user_id, agent_id=agent_id, title=body.title.strip() or "新对话")
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.get("/projects/{project_id}/agent-sessions/{session_id}/messages", response_model=list[MessageOut])
def list_session_messages(project_id: int, session_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[MessageOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    sess = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
    if sess is None:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在")
    rows = db.scalars(select(AgentMessage).where(AgentMessage.session_id == session_id).order_by(AgentMessage.id.asc())).all()
    return [MessageOut.model_validate(m) for m in rows]


@router.post("/projects/{project_id}/agent-sessions/{session_id}/cancel", response_model=SessionOut)
def cancel_session(project_id: int, session_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    sess = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
    if sess is None:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在")
    sess.status = "cancelled"
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.post("/projects/{project_id}/agent-sessions/{session_id}/chat")
async def chat_turn(project_id: int, session_id: int, body: ChatTurnRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    org_id, _ = require_project_role(db, auth, project_id, min_role="viewer")
    sess = db.scalar(select(AgentSession).where(AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id))
    if sess is None:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在")
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    agent_cfg = next((a for a in agents if a.id == sess.agent_id), agents[0])
    model_cfg = None
    mid = body.model_id or agent_cfg.default_model_id
    if mid:
        model_cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == mid, ModelConfig.organization_id == org_id))
    return await run_agent_turn(
        db,
        auth=auth,
        project_id=project_id,
        session=sess,
        agent_cfg=agent_cfg,
        model_cfg=model_cfg,
        user_message=body.message,
        load_skill_slugs=body.load_skill_slugs,
    )


@router.post("/projects/{project_id}/agent-sessions/{session_id}/stream")
async def stream_chat_turn(project_id: int, session_id: int, body: ChatTurnRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> StreamingResponse:
    """SSE 流式推送 Agent 对话、工具调用事件与人工审批卡片。"""
    result = await chat_turn(project_id, session_id, body, auth, db)

    async def event_stream():
        yield f"event: meta\ndata: {json.dumps({'session_id': result['session_id'], 'trace_id': result['trace_id'], 'loaded_skills': result['loaded_skills']}, ensure_ascii=False)}\n\n"
        for ev in result["tool_events"]:
            yield f"event: tool_call\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        for ap in result["pending_approvals"]:
            yield f"event: approval_required\ndata: {json.dumps(ap, ensure_ascii=False)}\n\n"
        yield f"event: delta\ndata: {json.dumps({'text': result['reply']}, ensure_ascii=False)}\n\n"
        yield "event: done\ndata: [DONE]\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@router.get("/projects/{project_id}/agent-approvals", response_model=list[ApprovalOut])
def list_approvals(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[ApprovalOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows = db.scalars(select(AgentApproval).where(AgentApproval.project_id == project_id).order_by(AgentApproval.id.desc()).limit(50)).all()
    return [ApprovalOut.model_validate(a) for a in rows]


@router.post("/projects/{project_id}/agent-approvals/{approval_id}/decide", response_model=ApprovalOut)
def decide_approval(project_id: int, approval_id: int, body: ApprovalDecisionRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> ApprovalOut:
    ap = AgentPlatformService.decide_and_execute_approval(
        db, auth, project_id, approval_id, approve=body.approve, override_args=body.override_args
    )
    return ApprovalOut.model_validate(ap)


# ─── AI 测试用例生成审核入库闭环 ─────────────────────────────────────────────

@router.post("/projects/{project_id}/ai/case-generation/draft")
def draft_cases(project_id: int, body: CaseGenDraftRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    return AgentPlatformService.generate_case_drafts(db, auth, project_id, requirement_text=body.requirement_text, api_definition_id=body.api_definition_id)


@router.post("/projects/{project_id}/ai/case-generation/commit")
def commit_cases(project_id: int, body: CaseGenCommitRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return AgentPlatformService.commit_approved_case_drafts(db, auth, project_id, suite_id=body.suite_id, approved_cases=body.approved_cases)
