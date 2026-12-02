"""按显式范围、角色模板和项目登记解析 Worker 可用工具。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import PROJECT_ROLE_RANK
from app.core.errors import AppError
from app.modules.agents.models import AgentConfig, McpServer
from app.modules.agents.plan_validator import ROLE_TEMPLATES, PlanNodeSpec
from app.modules.agents.tool_registry import PLATFORM_TOOLS


def resolve_platform_tools(node: PlanNodeSpec, cfg: AgentConfig, deps: Any) -> list[str]:
    """显式空范围表示没有工具。未声明范围才回退到角色模板，并且仍取权限交集。"""
    template = ROLE_TEMPLATES[node.role_template].default_tools
    requested = list(node.tool_scope) if node.tool_scope_explicit else list(node.tool_scope or template)
    user_rank = PROJECT_ROLE_RANK[deps.user_project_role]
    allowed: list[str] = []
    for key in dict.fromkeys(requested):
        spec = PLATFORM_TOOLS.get(key)
        if spec is None or key not in template or key not in set(cfg.allowed_tools or []):
            continue
        if user_rank < PROJECT_ROLE_RANK[spec.permission]:
            continue
        if (spec.has_side_effects or spec.requires_approval) and not node.tool_scope_explicit:
            continue
        if key in {"inspect_workspace", "analyze_project_build", "generate_test_points"} and not node.tool_scope_explicit:
            continue
        if key == "load_skill_content" and not deps.skill_scope:
            continue
        if key == "search_knowledge" and len(deps.knowledge_base_ids or ()) != 1:
            continue
        allowed.append(key)
    return allowed


def load_approved_mcp_servers(db: Session, project_id: int, cfg: AgentConfig, node: PlanNodeSpec) -> list[McpServer]:
    """节点没有点名的 MCP 不会被悄悄打开。未知或未启用的服务直接拒绝。"""
    requested = [int(item) for item in node.mcp_ids or []]
    if not requested:
        return []
    bound = {int(item) for item in (cfg.allowed_mcp_ids or [])}
    servers = list(db.scalars(select(McpServer).where(
        McpServer.project_id == project_id, McpServer.id.in_(requested), McpServer.enabled.is_(True),
    )).all())
    found = {server.id for server in servers}
    if found != set(requested) or not found <= bound:
        raise AppError(403, "MCP_NOT_APPROVED", "计划引用了未启用或不在 Agent 授权范围内的 MCP 服务")
    return servers


def mcp_tool_visible(metadata: dict[str, Any], access: str) -> bool:
    """只读接入只接受服务端标记了 readOnlyHint 的工具，描述文本不作为权限依据。"""
    if access != "read_only":
        return True
    annotations = metadata.get("annotations") if isinstance(metadata.get("annotations"), dict) else {}
    return bool(annotations.get("readOnlyHint"))


def reject_unapproved_mcp(db: Session, project_id: int, nodes: list[PlanNodeSpec]) -> list[str]:
    enabled = set(db.scalars(select(McpServer.id).where(McpServer.project_id == project_id, McpServer.enabled.is_(True))).all())
    errors: list[str] = []
    for node in nodes:
        unknown = [item for item in node.mcp_ids if item not in enabled]
        if unknown:
            errors.append(f"节点 {node.node_key} 引用了未登记的 MCP 服务")
    return errors
