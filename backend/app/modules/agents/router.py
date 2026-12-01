"""Agent、LLM 模型中心、Skill、Tool、MCP、实时 SSE 会话与人工审批 REST API 路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.modules.agents.approval_service import ApprovalService
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import (
    AgentMessage,
    AgentSession,
    ToolExecutionLog,
)
from app.modules.agents.runtime import (
    clear_session_cancelled,
    mark_session_cancelled,
    run_agent_turn,
    stream_agent_turn,
)
from app.modules.agents.schemas import (
    AgentConfigCreate,
    AgentConfigOut,
    AgentConfigUpdate,
    AgentSkillCreate,
    AgentSkillOut,
    AgentSkillUpdate,
    ApprovalDecisionRequest,
    ApprovalOut,
    ApprovalReapplyRequest,
    CaseGenCommitRequest,
    CaseGenDraftRequest,
    ChatTurnRequest,
    McpServerCreate,
    McpServerOut,
    McpServerUpdate,
    McpToolToggleRequest,
    MessageOut,
    ModelConfigCreate,
    ModelConfigOut,
    ModelConfigUpdate,
    ModelProviderCreate,
    ModelProviderOut,
    ModelProviderUpdate,
    PaginatedMessagesOut,
    SessionCreate,
    SessionOut,
    ToolExecutionLogOut,
)
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.tool_registry import PLATFORM_TOOLS

router = APIRouter(tags=["agents"])


# ─── 模型供应商与模型管理中心 ────────────────────────────────────────────────


@router.get("/organizations/{organization_id}/model-providers", response_model=list[ModelProviderOut])
def list_model_providers(
    organization_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[ModelProviderOut]:
    return [ModelProviderOut.model_validate(p) for p in ModelCenterService.list_providers(db, auth, organization_id)]


@router.post(
    "/organizations/{organization_id}/model-providers",
    response_model=ModelProviderOut,
    status_code=status.HTTP_201_CREATED,
)
def create_model_provider(
    organization_id: int,
    body: ModelProviderCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelProviderOut:
    return ModelProviderOut.model_validate(
        ModelCenterService.create_provider(db, auth, organization_id, body.model_dump())
    )


@router.patch("/organizations/{organization_id}/model-providers/{provider_id}", response_model=ModelProviderOut)
def update_model_provider(
    organization_id: int,
    provider_id: int,
    body: ModelProviderUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelProviderOut:
    return ModelProviderOut.model_validate(
        ModelCenterService.update_provider(db, auth, organization_id, provider_id, body.model_dump(exclude_unset=True))
    )


@router.post("/organizations/{organization_id}/model-providers/{provider_id}/discover")
def discover_provider_models(
    organization_id: int,
    provider_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ModelCenterService.discover_provider_models(db, auth, organization_id, provider_id)


@router.get("/organizations/{organization_id}/models", response_model=list[ModelConfigOut])
def list_models(
    organization_id: int,
    model_kind: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ModelConfigOut]:
    return [
        ModelConfigOut.model_validate(m)
        for m in ModelCenterService.list_models(db, auth, organization_id, model_kind=model_kind)
    ]


@router.post("/organizations/{organization_id}/models", response_model=ModelConfigOut, status_code=status.HTTP_201_CREATED)
def create_model(
    organization_id: int,
    body: ModelConfigCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(ModelCenterService.create_model(db, auth, organization_id, body.model_dump()))


@router.patch("/organizations/{organization_id}/models/{model_id}", response_model=ModelConfigOut)
def update_model(
    organization_id: int,
    model_id: int,
    body: ModelConfigUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(
        ModelCenterService.update_model(db, auth, organization_id, model_id, body.model_dump(exclude_unset=True))
    )


@router.post("/organizations/{organization_id}/models/{model_id}/toggle", response_model=ModelConfigOut)
def toggle_model(
    organization_id: int,
    model_id: int,
    is_active: bool = Query(...),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ModelConfigOut:
    return ModelConfigOut.model_validate(
        ModelCenterService.toggle_model(db, auth, organization_id, model_id, is_active=is_active)
    )


@router.post("/organizations/{organization_id}/models/{model_id}/test")
def test_model(
    organization_id: int,
    model_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ModelCenterService.test_model_connectivity(db, auth, organization_id, model_id)


# ─── Agent / Tool / Skill / MCP ──────────────────────────────────────────────


@router.get("/projects/{project_id}/agents", response_model=list[AgentConfigOut])
def list_agents(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentConfigOut]:
    return [AgentConfigOut.model_validate(a) for a in AgentPlatformService.list_agents(db, auth, project_id)]


@router.post("/projects/{project_id}/agents", response_model=AgentConfigOut, status_code=status.HTTP_201_CREATED)
def create_agent(
    project_id: int,
    body: AgentConfigCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentConfigOut:
    return AgentConfigOut.model_validate(AgentPlatformService.create_agent(db, auth, project_id, body.model_dump()))


@router.patch("/projects/{project_id}/agents/{agent_id}", response_model=AgentConfigOut)
def update_agent(
    project_id: int,
    agent_id: int,
    body: AgentConfigUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentConfigOut:
    return AgentConfigOut.model_validate(
        AgentPlatformService.update_agent(db, auth, project_id, agent_id, body.model_dump(exclude_unset=True))
    )


@router.get("/projects/{project_id}/tools")
def list_tools(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return [
        {
            "name": t.name,
            "category": t.category,
            "description": t.description,
            "json_schema": t.json_schema,
            "return_contract": t.return_contract,
            "permission": t.permission,
            "risk_level": t.risk_level,
            "has_side_effects": t.has_side_effects,
            "requires_approval": t.requires_approval,
            "timeout_seconds": t.timeout_seconds,
        }
        for t in PLATFORM_TOOLS.values()
    ]


@router.get("/projects/{project_id}/tool-logs", response_model=list[ToolExecutionLogOut])
def list_tool_logs(
    project_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ToolExecutionLogOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    rows = db.scalars(
        select(ToolExecutionLog)
        .where(ToolExecutionLog.project_id == project_id)
        .order_by(ToolExecutionLog.id.desc())
        .limit(limit)
    ).all()
    return [ToolExecutionLogOut.model_validate(r) for r in rows]


@router.get("/projects/{project_id}/skills", response_model=list[AgentSkillOut])
def list_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.list_skills(db, auth, project_id)]


@router.post("/projects/{project_id}/skills", response_model=AgentSkillOut, status_code=status.HTTP_201_CREATED)
def create_skill(
    project_id: int,
    body: AgentSkillCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentSkillOut:
    return AgentSkillOut.model_validate(SkillManagerService.create_skill(db, auth, project_id, body.model_dump()))


@router.patch("/projects/{project_id}/skills/{skill_id}", response_model=AgentSkillOut)
def update_skill(
    project_id: int,
    skill_id: int,
    body: AgentSkillUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentSkillOut:
    return AgentSkillOut.model_validate(
        SkillManagerService.update_skill(db, auth, project_id, skill_id, body.model_dump(exclude_unset=True))
    )


@router.post("/projects/{project_id}/skills/import-local", response_model=list[AgentSkillOut])
def import_local_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.import_local_skills(db, auth, project_id)]


@router.get("/projects/{project_id}/skills/export")
def export_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return SkillManagerService.export_skills_bundle(db, auth, project_id)


@router.post("/projects/{project_id}/skills/import", response_model=list[AgentSkillOut])
def import_skills_bundle(
    project_id: int,
    bundle: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.import_skills_bundle(db, auth, project_id, bundle)]


@router.get("/projects/{project_id}/mcp-servers", response_model=list[McpServerOut])
def list_mcp_servers(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[McpServerOut]:
    return [McpServerOut.model_validate(s) for s in McpManagerService.list_servers(db, auth, project_id)]


@router.post("/projects/{project_id}/mcp-servers", response_model=McpServerOut, status_code=status.HTTP_201_CREATED)
def create_mcp_server(
    project_id: int,
    body: McpServerCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> McpServerOut:
    return McpServerOut.model_validate(McpManagerService.create_server(db, auth, project_id, body.model_dump()))


@router.patch("/projects/{project_id}/mcp-servers/{server_id}", response_model=McpServerOut)
def update_mcp_server(
    project_id: int,
    server_id: int,
    body: McpServerUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> McpServerOut:
    return McpServerOut.model_validate(
        McpManagerService.update_server(db, auth, project_id, server_id, body.model_dump(exclude_unset=True))
    )


@router.post("/projects/{project_id}/mcp-servers/{server_id}/discover")
async def discover_mcp(
    project_id: int,
    server_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await McpManagerService.discover_tools(db, auth, project_id, server_id)


@router.post("/projects/{project_id}/mcp-servers/{server_id}/tools/toggle", response_model=McpServerOut)
def toggle_mcp_tool(
    project_id: int,
    server_id: int,
    body: McpToolToggleRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> McpServerOut:
    return McpServerOut.model_validate(
        McpManagerService.toggle_tool(db, auth, project_id, server_id, tool_name=body.tool_name, enabled=body.enabled)
    )


# ─── 会话、分页消息、实时 SSE 流式对话与审批恢复 ─────────────────────────────


def _get_user_session(db: Session, project_id: int, session_id: int, user_id: int) -> AgentSession:
    sess = db.scalar(
        select(AgentSession).where(
            AgentSession.id == session_id, AgentSession.project_id == project_id, AgentSession.user_id == user_id
        )
    )
    if sess is None:
        raise AppError(404, "SESSION_NOT_FOUND", "会话不存在")
    return sess


@router.get("/projects/{project_id}/agent-sessions", response_model=list[SessionOut])
def list_sessions(
    project_id: int,
    include_archived: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[SessionOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(AgentSession).where(AgentSession.project_id == project_id, AgentSession.user_id == auth.user_id)
    if not include_archived:
        stmt = stmt.where(AgentSession.status != "archived")
    rows = db.scalars(stmt.order_by(AgentSession.id.desc())).all()
    return [SessionOut.model_validate(s) for s in rows]


@router.post("/projects/{project_id}/agent-sessions", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
def create_session(
    project_id: int,
    body: SessionCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    agent_id = body.agent_id or (agents[0].id if agents else None)
    sess = AgentSession(
        project_id=project_id, user_id=auth.user_id, agent_id=agent_id, title=body.title.strip() or "新对话"
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.get("/projects/{project_id}/agent-sessions/{session_id}/messages", response_model=list[MessageOut])
def list_session_messages(
    project_id: int,
    session_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MessageOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    _get_user_session(db, project_id, session_id, auth.user_id)
    rows = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return [MessageOut.model_validate(m) for m in rows]


@router.get("/projects/{project_id}/agent-sessions/{session_id}/messages/page", response_model=PaginatedMessagesOut)
def list_session_messages_paginated(
    project_id: int,
    session_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedMessagesOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    _get_user_session(db, project_id, session_id, auth.user_id)
    total = db.scalar(select(func.count(AgentMessage.id)).where(AgentMessage.session_id == session_id)) or 0
    rows = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return PaginatedMessagesOut(items=[MessageOut.model_validate(m) for m in rows], total=total, page=page, page_size=page_size)


@router.post("/projects/{project_id}/agent-sessions/{session_id}/cancel", response_model=SessionOut)
def cancel_session(
    project_id: int,
    session_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    sess = _get_user_session(db, project_id, session_id, auth.user_id)
    mark_session_cancelled(sess.id)
    sess.status = "cancelled"
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.post("/projects/{project_id}/agent-sessions/{session_id}/archive", response_model=SessionOut)
def archive_session(
    project_id: int,
    session_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    sess = _get_user_session(db, project_id, session_id, auth.user_id)
    sess.status = "archived"
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.post("/projects/{project_id}/agent-sessions/{session_id}/restore", response_model=SessionOut)
def restore_session(
    project_id: int,
    session_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SessionOut:
    require_project_role(db, auth, project_id, min_role="viewer")
    sess = _get_user_session(db, project_id, session_id, auth.user_id)
    clear_session_cancelled(sess.id)
    sess.status = "active"
    db.commit()
    db.refresh(sess)
    return SessionOut.model_validate(sess)


@router.post("/projects/{project_id}/agent-sessions/{session_id}/chat")
async def chat_turn(
    project_id: int,
    session_id: int,
    body: ChatTurnRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    org_id, role = require_project_role(db, auth, project_id, min_role="viewer")
    sess = _get_user_session(db, project_id, session_id, auth.user_id)
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    agent_cfg = next((a for a in agents if a.id == sess.agent_id), agents[0])
    if not agent_cfg.enabled:
        raise AppError(400, "AGENT_DISABLED", f"Agent {agent_cfg.name} 已停用")
    model_chain = ModelCenterService.resolve_model_chain(
        db,
        org_id,
        explicit_model_id=body.model_id,
        agent_default_model_id=agent_cfg.default_model_id,
        routing_tag=body.routing_tag,
    )
    return await run_agent_turn(
        db,
        auth=auth,
        organization_id=org_id,
        project_id=project_id,
        user_project_role=role,
        session=sess,
        agent_cfg=agent_cfg,
        model_chain=model_chain,
        user_message=body.message,
        load_skill_slugs=body.load_skill_slugs,
        structured_output_schema=body.structured_output_schema,
        submit_as_job=body.submit_as_job,
    )


@router.post("/projects/{project_id}/agent-sessions/{session_id}/stream")
async def stream_chat_turn(
    project_id: int,
    session_id: int,
    body: ChatTurnRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """真正实时 SSE 流式推送（逐 Token / 逐工具事件推送，绝不等待整轮生成完成后再一次性输出）。"""
    org_id, role = require_project_role(db, auth, project_id, min_role="viewer")
    sess = _get_user_session(db, project_id, session_id, auth.user_id)
    agents = AgentPlatformService.list_agents(db, auth, project_id)
    agent_cfg = next((a for a in agents if a.id == sess.agent_id), agents[0])
    if not agent_cfg.enabled:
        raise AppError(400, "AGENT_DISABLED", f"Agent {agent_cfg.name} 已停用")
    model_chain = ModelCenterService.resolve_model_chain(
        db,
        org_id,
        explicit_model_id=body.model_id,
        agent_default_model_id=agent_cfg.default_model_id,
        routing_tag=body.routing_tag,
    )
    # 提前在流启动前校验状态与模型能力，保证 HTTP 400 错误正常返回
    if sess.status in {"cancelled", "archived"}:
        raise AppError(400, "SESSION_NOT_ACTIVE", f"会话状态为 {sess.status}，无法继续对话")
    for m_cfg in model_chain:
        ModelCenterService.validate_model_capabilities(
            m_cfg,
            require_tool_calling=bool(agent_cfg.allowed_tools),
            require_streaming=True,
            require_structured_output=body.structured_output_schema != "none",
        )

    event_gen = stream_agent_turn(
        db,
        auth=auth,
        organization_id=org_id,
        project_id=project_id,
        user_project_role=role,
        session=sess,
        agent_cfg=agent_cfg,
        model_chain=model_chain,
        user_message=body.message,
        load_skill_slugs=body.load_skill_slugs,
        structured_output_schema=body.structured_output_schema,
    )
    return StreamingResponse(
        event_gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/projects/{project_id}/agent-approvals", response_model=list[ApprovalOut])
def list_approvals(
    project_id: int,
    session_id: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ApprovalOut]:
    rows = ApprovalService.list_approvals(db, auth, project_id, session_id=session_id)
    return [ApprovalOut.model_validate(a) for a in rows]


@router.post("/projects/{project_id}/agent-approvals/{approval_id}/decide", response_model=ApprovalOut)
async def decide_approval(
    project_id: int,
    approval_id: int,
    body: ApprovalDecisionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApprovalOut:
    if body.resume_session:
        res = await ApprovalService.decide_and_resume_session(
            db,
            auth,
            project_id,
            approval_id,
            approve=body.approve,
            override_args=body.override_args,
            decision_note=body.decision_note,
        )
        return ApprovalOut.model_validate(res["approval"])
    ap = ApprovalService.decide_and_execute_approval(
        db,
        auth,
        project_id,
        approval_id,
        approve=body.approve,
        override_args=body.override_args,
        decision_note=body.decision_note,
    )
    return ApprovalOut.model_validate(ap)


@router.post("/projects/{project_id}/agent-approvals/{approval_id}/resume")
async def resume_after_approval(
    project_id: int,
    approval_id: int,
    body: ApprovalDecisionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """批准/拒绝审批并通过 Pydantic AI DeferredToolResults 恢复原会话继续生成。"""
    res = await ApprovalService.decide_and_resume_session(
        db,
        auth,
        project_id,
        approval_id,
        approve=body.approve,
        override_args=body.override_args,
        decision_note=body.decision_note,
    )
    return {
        "approval": ApprovalOut.model_validate(res["approval"]).model_dump(mode="json"),
        "resumed_turn": res["resumed_turn"],
    }


@router.post("/projects/{project_id}/agent-approvals/{approval_id}/reapply", response_model=ApprovalOut)
def reapply_approval(
    project_id: int,
    approval_id: int,
    body: ApprovalReapplyRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApprovalOut:
    ap = ApprovalService.reapply_approval(
        db,
        auth,
        project_id,
        approval_id,
        actual_args=body.actual_args,
        expires_minutes=body.expires_minutes,
    )
    return ApprovalOut.model_validate(ap)


# ─── AI 测试用例生成审核入库闭环 ─────────────────────────────────────────────


@router.post("/projects/{project_id}/ai/case-generation/draft")
def draft_cases(
    project_id: int,
    body: CaseGenDraftRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return AgentPlatformService.generate_case_drafts(
        db, auth, project_id, requirement_text=body.requirement_text, api_definition_id=body.api_definition_id
    )


@router.post("/projects/{project_id}/ai/case-generation/commit")
def commit_cases(
    project_id: int,
    body: CaseGenCommitRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return AgentPlatformService.commit_approved_case_drafts(
        db, auth, project_id, suite_id=body.suite_id, approved_cases=body.approved_cases
    )
