"""Agent 配置、工具目录与审计日志、Skill 与 MCP Server 治理 REST API 子路由。"""
from __future__ import annotations

import base64
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.agents.governance_admin_service import (
    delete_mcp_server,
    delete_skill,
    get_mcp_server_references,
    get_skill_references,
    import_skills_with_policy,
    preview_skills_import,
    validate_mcp_debug_policy,
)
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.models import AgentApproval, McpServer, ToolExecutionLog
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
    McpToolDebugRequest,
    McpToolToggleRequest,
    ToolExecutionLogOut,
)
from app.modules.agents.service import AgentPlatformService
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.tool_registry import PLATFORM_TOOLS
from app.modules.agents.workspace_models import SuperAgentEvent, SuperAgentTask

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


@governance_router.get("/projects/{project_id}/tool-logs/paged", response_model=PaginatedResponse[ToolExecutionLogOut])
def list_tool_logs_paged(
    project_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    tool_name: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    tool_source: str | None = Query(default=None),
    task_id: int | None = Query(default=None),
    trace_id: str | None = Query(default=None),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ToolExecutionLogOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(ToolExecutionLog).where(ToolExecutionLog.project_id == project_id)
    if tool_name:
        stmt = stmt.where(ToolExecutionLog.tool_name.ilike(f"%{tool_name.strip()}%"))
    if status_filter:
        stmt = stmt.where(ToolExecutionLog.status == status_filter.strip())
    if tool_source:
        stmt = stmt.where(ToolExecutionLog.tool_source == tool_source.strip())
    if trace_id:
        stmt = stmt.where(ToolExecutionLog.trace_id == trace_id.strip())
    if start_at is not None:
        stmt = stmt.where(ToolExecutionLog.created_at >= start_at)
    if end_at is not None:
        stmt = stmt.where(ToolExecutionLog.created_at <= end_at)
    if task_id is not None:
        task = db.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task_id, SuperAgentTask.project_id == project_id))
        if task is None:
            return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)
        conds = [ToolExecutionLog.session_id == task.session_id, ToolExecutionLog.approval_id.in_(select(AgentApproval.id).where(AgentApproval.task_id == task_id))]
        if task.correlation_id:
            conds.append(ToolExecutionLog.trace_id == task.correlation_id)
        conds.append(ToolExecutionLog.trace_id.in_(select(SuperAgentEvent.trace_id).where(SuperAgentEvent.task_id == task_id, SuperAgentEvent.trace_id != "")))
        stmt = stmt.where(or_(*conds))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(stmt.order_by(ToolExecutionLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    return PaginatedResponse(items=[ToolExecutionLogOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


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


async def _parse_skill_import_request(request: Request, conflict_strategy_q: str | None) -> tuple[bytes | None, str | None, dict[str, Any] | None, str, int]:
    ctype = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ctype:
        form = await request.form()
        up = form.get("file")
        raw_bytes = await up.read() if hasattr(up, "read") else None
        filename = getattr(up, "filename", None)
        strategy = str(form.get("conflict_strategy") or conflict_strategy_q or "skip")
        return raw_bytes, filename, None, strategy, 5 * 1024 * 1024
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise AppError(422, "INVALID_IMPORT_PAYLOAD", f"请求体解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise AppError(422, "INVALID_IMPORT_PAYLOAD", "请求体必须为 JSON 对象")
    if payload.get("content") is not None:
        raw = base64.b64decode(payload["content"]) if payload.get("is_base64") else str(payload["content"]).encode("utf-8")
        raw_bytes, filename, bundle = raw, payload.get("filename"), None
    else:
        raw_bytes, filename, bundle = None, payload.get("filename"), payload
    strategy = str(payload.get("conflict_strategy") or conflict_strategy_q or "skip")
    max_bytes = max(1, min(int(payload.get("max_archive_bytes") or 5 * 1024 * 1024), 5 * 1024 * 1024))
    return raw_bytes, filename, bundle, strategy, max_bytes


@governance_router.post("/projects/{project_id}/skills/import/preview")
async def preview_skills_import_endpoint(
    project_id: int,
    request: Request,
    conflict_strategy: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_bytes, filename, bundle, strategy, max_bytes = await _parse_skill_import_request(request, conflict_strategy)
    res = preview_skills_import(db, auth, project_id, raw_bytes=raw_bytes, filename=filename, bundle=bundle, conflict_strategy=strategy, max_archive_bytes=max_bytes)
    return {k: v for k, v in res.items() if k != "_parsed_skills"}


@governance_router.post("/projects/{project_id}/skills/import", response_model=list[AgentSkillOut])
async def import_skills_bundle(
    project_id: int,
    request: Request,
    conflict_strategy: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[AgentSkillOut]:
    raw_bytes, filename, bundle, strategy, _ = await _parse_skill_import_request(request, conflict_strategy or "overwrite")
    skills = import_skills_with_policy(db, auth, project_id, raw_bytes=raw_bytes, filename=filename, bundle=bundle, conflict_strategy=strategy)
    return [AgentSkillOut.model_validate(s) for s in skills]


@governance_router.get("/projects/{project_id}/skills/{skill_id}/references")
def skill_references(
    project_id: int,
    skill_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_skill_references(db, auth, project_id, skill_id)


@governance_router.delete("/projects/{project_id}/skills/{skill_id}")
def delete_skill_endpoint(
    project_id: int,
    skill_id: int,
    force: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return delete_skill(db, auth, project_id, skill_id, force=force)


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


@governance_router.get("/projects/{project_id}/mcp-servers/{server_id}/references")
def mcp_server_references(
    project_id: int,
    server_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="viewer")
    srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
    if srv is None:
        raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
    refs = get_mcp_server_references(db, project_id, server_id)
    return {"server_id": srv.id, "name": srv.name, "agents": {"count": len(refs), "items": refs}, "can_delete": not any(r["enabled"] for r in refs)}


@governance_router.delete("/projects/{project_id}/mcp-servers/{server_id}")
def delete_mcp_server_endpoint(
    project_id: int,
    server_id: int,
    force: bool = Query(default=False),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return delete_mcp_server(db, auth, project_id, server_id, force=force)


@governance_router.post("/projects/{project_id}/mcp-servers/{server_id}/tools/{tool_name}/debug")
async def debug_mcp_tool(
    project_id: int,
    server_id: int,
    tool_name: str,
    body: McpToolDebugRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Schema 驱动的受控 MCP 工具调试（保留角色权限、白名单、SSRF/Egress、只读与审批校验）。"""
    _, role = require_project_role(db, auth, project_id, min_role="tester")
    srv = McpManagerService._validate_mcp_tool_call(db, auth, project_id, server_id, tool_name, body.arguments)
    policy_info = validate_mcp_debug_policy(
        db, auth, project_id, srv, tool_name, role, approval_id=body.approval_id, confirm_side_effect=body.confirm_side_effect
    )
    if body.validate_only:
        return {"ok": True, "validated": True, "server_id": server_id, "tool_name": tool_name, **policy_info}
    res = await McpManagerService.call_mcp_tool(db, auth, project_id, server_id, tool_name, body.arguments, trace_id="mcp_debug")
    return {"ok": True, **policy_info, **res}
