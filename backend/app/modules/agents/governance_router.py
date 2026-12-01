"""Agent 配置、工具目录与审计日志、Skill 与 MCP Server 治理 REST API 子路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.models import ToolExecutionLog
from app.modules.agents.schemas import (
    AgentConfigCreate,
    AgentConfigOut,
    AgentConfigUpdate,
    AgentSkillCreate,
    AgentSkillOut,
    AgentSkillUpdate,
    McpServerCreate,
    McpServerOut,
    McpServerUpdate,
    McpToolToggleRequest,
    ToolExecutionLogOut,
)
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.tool_registry import PLATFORM_TOOLS

governance_router = APIRouter()


@governance_router.get("/projects/{project_id}/agents", response_model=list[AgentConfigOut])
def list_agents(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentConfigOut]:
    return [AgentConfigOut.model_validate(a) for a in AgentPlatformService.list_agents(db, auth, project_id)]


@governance_router.post("/projects/{project_id}/agents", response_model=AgentConfigOut, status_code=status.HTTP_201_CREATED)
def create_agent(
    project_id: int,
    body: AgentConfigCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentConfigOut:
    return AgentConfigOut.model_validate(AgentPlatformService.create_agent(db, auth, project_id, body.model_dump()))


@governance_router.patch("/projects/{project_id}/agents/{agent_id}", response_model=AgentConfigOut)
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


@governance_router.get("/projects/{project_id}/tools")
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


@governance_router.get("/projects/{project_id}/tool-logs", response_model=list[ToolExecutionLogOut])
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


@governance_router.get("/projects/{project_id}/skills", response_model=list[AgentSkillOut])
def list_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.list_skills(db, auth, project_id)]


@governance_router.post("/projects/{project_id}/skills", response_model=AgentSkillOut, status_code=status.HTTP_201_CREATED)
def create_skill(
    project_id: int,
    body: AgentSkillCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> AgentSkillOut:
    return AgentSkillOut.model_validate(SkillManagerService.create_skill(db, auth, project_id, body.model_dump()))


@governance_router.patch("/projects/{project_id}/skills/{skill_id}", response_model=AgentSkillOut)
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


@governance_router.post("/projects/{project_id}/skills/import-local", response_model=list[AgentSkillOut])
def import_local_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.import_local_skills(db, auth, project_id)]


@governance_router.get("/projects/{project_id}/skills/export")
def export_skills(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return SkillManagerService.export_skills_bundle(db, auth, project_id)


@governance_router.post("/projects/{project_id}/skills/import", response_model=list[AgentSkillOut])
def import_skills_bundle(
    project_id: int,
    bundle: dict[str, Any],
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[AgentSkillOut]:
    return [AgentSkillOut.model_validate(s) for s in SkillManagerService.import_skills_bundle(db, auth, project_id, bundle)]


@governance_router.get("/projects/{project_id}/mcp-servers", response_model=list[McpServerOut])
def list_mcp_servers(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[McpServerOut]:
    return [McpServerOut.model_validate(s) for s in McpManagerService.list_servers(db, auth, project_id)]


@governance_router.post(
    "/projects/{project_id}/mcp-servers", response_model=McpServerOut, status_code=status.HTTP_201_CREATED
)
def create_mcp_server(
    project_id: int,
    body: McpServerCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> McpServerOut:
    return McpServerOut.model_validate(McpManagerService.create_server(db, auth, project_id, body.model_dump()))


@governance_router.patch("/projects/{project_id}/mcp-servers/{server_id}", response_model=McpServerOut)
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


@governance_router.post("/projects/{project_id}/mcp-servers/{server_id}/discover")
async def discover_mcp(
    project_id: int,
    server_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return await McpManagerService.discover_tools(db, auth, project_id, server_id)


@governance_router.post("/projects/{project_id}/mcp-servers/{server_id}/tools/toggle", response_model=McpServerOut)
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
