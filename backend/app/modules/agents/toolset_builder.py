"""Pydantic AI 原生 FunctionToolset 动态构建器（平台原生工具 + MCP Server 工具）与会话取消信号。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import jsonschema
from pydantic_ai import ApprovalRequired, RunContext
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.models import AgentConfig, AgentSession, McpServer
from app.modules.agents.tool_permission import mcp_tool_visible
from app.modules.agents.tool_registry import PLATFORM_TOOLS, ToolSpec, execute_platform_tool

# 运行中会话的即时取消标记集合
_CANCELLED_SESSIONS: set[int] = set()


def mark_session_cancelled(session_id: int) -> None:
    """触发运行中会话的即时取消信号。"""
    _CANCELLED_SESSIONS.add(session_id)


def clear_session_cancelled(session_id: int) -> None:
    """清除会话取消信号（用于恢复/新建会话）。"""
    _CANCELLED_SESSIONS.discard(session_id)


def is_session_cancelled(session_id: int) -> bool:
    """检查会话是否已被标记取消。"""
    return session_id in _CANCELLED_SESSIONS


@dataclass
class AgentRunDeps:
    db: Session
    auth: AuthContext
    project_id: int
    organization_id: int
    user_project_role: str
    session: AgentSession
    agent_cfg: AgentConfig
    trace: TraceRecorder
    tool_events: list[dict[str, Any]]
    pending_approvals: list[dict[str, Any]]
    tool_call_count: int = 0
    knowledge_base_ids: tuple[int | None, ...] | None = None
    skill_scope: frozenset[str] | None = None
    check_session_cancellation: bool = True


def _make_platform_handler(t_name: str, t_spec: ToolSpec):
    def _handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
        deps = ctx.deps
        if deps.check_session_cancellation and (is_session_cancelled(deps.session.id) or deps.session.status == "cancelled"):
            raise AppError(400, "SESSION_CANCELLED", "会话已取消，终止工具执行")
        if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
            return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False)
        deps.tool_call_count += 1

        if t_spec.requires_approval and deps.agent_cfg.require_approval_for_side_effects and not ctx.tool_call_approved:
            raise ApprovalRequired(
                metadata={
                    "tool_name": t_name,
                    "risk_level": t_spec.risk_level,
                    "permission": t_spec.permission,
                    "description": t_spec.description,
                }
            )

        try:
            jsonschema.validate(kwargs, t_spec.json_schema)
            if t_name == "load_skill_content" and deps.skill_scope is not None and kwargs.get("slug") not in deps.skill_scope:
                raise AppError(403, "SKILL_SCOPE_DENIED", "该 Skill 超出当前节点授权范围")
            if t_name == "search_knowledge" and deps.knowledge_base_ids is not None:
                scope = deps.knowledge_base_ids
                if len(scope) != 1:
                    raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "请使用已提供的多知识库检索片段")
                kwargs["knowledge_base_id"] = scope[0]
            result = execute_platform_tool(
                deps.db,
                deps.auth,
                deps.project_id,
                t_name,
                kwargs,
                session_id=deps.session.id,
                trace_id=deps.trace.trace_id,
            )
            safe_result = redact_sensitive_data(result, max_depth=20)
            deps.tool_events.append({"tool": t_name, "args": redact_sensitive_data(kwargs), "status": "succeeded", "result": safe_result})
            deps.trace.log_event("tool_call", {"tool": t_name, "status": "succeeded"})
            return json.dumps(safe_result, ensure_ascii=False)[:6000]
        except Exception as exc:  # noqa: BLE001
            err = redact_sensitive_text(str(exc))
            deps.tool_events.append({"tool": t_name, "args": redact_sensitive_data(kwargs), "status": "failed", "error": err})
            return json.dumps({"error": err}, ensure_ascii=False)

    _handler.__name__ = t_name
    return _handler


def _resolve_mcp_tool_policy(srv: McpServer, raw_name: str, t_meta: dict[str, Any]) -> tuple[bool, str]:
    """结合本地逐工具风险策略与外部 advisory annotations 判定是否需要审批。"""
    local_policy = (srv.tool_policies_json or {}).get(raw_name)
    if isinstance(local_policy, dict):
        risk = str(local_policy.get("risk_level") or "side_effect_high")
        if "requires_approval" in local_policy:
            return bool(local_policy["requires_approval"]), risk
        return risk != "read_only", risk
    # 外部 readOnlyHint 仅作建议；无本地放行策略时，非显式只读工具默认按副作用需审批处理
    annotations = t_meta.get("annotations") if isinstance(t_meta.get("annotations"), dict) else {}
    advisory_ro = annotations.get("readOnlyHint") is True and annotations.get("destructiveHint") is not True
    return (not advisory_ro), ("read_only" if advisory_ro else "side_effect_high")


def _make_mcp_handler(server_id: int, raw_name: str, full_name: str, *, requires_approval: bool, risk_level: str):
    async def _mcp_handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
        deps = ctx.deps
        if deps.check_session_cancellation and (is_session_cancelled(deps.session.id) or deps.session.status == "cancelled"):
            raise AppError(400, "SESSION_CANCELLED", "会话已取消，终止 MCP 工具执行")
        if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
            return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False)
        deps.tool_call_count += 1
        if requires_approval and deps.agent_cfg.require_approval_for_side_effects and not ctx.tool_call_approved:
            raise ApprovalRequired(
                metadata={
                    "tool_source": "mcp",
                    "mcp_server_id": server_id,
                    "tool_name": full_name,
                    "raw_tool_name": raw_name,
                    "risk_level": risk_level,
                    "description": f"MCP 工具调用 {raw_name}",
                }
            )
        safe_args = redact_sensitive_data(kwargs)
        res = await McpManagerService.call_mcp_tool(
            deps.db,
            deps.auth,
            deps.project_id,
            server_id,
            raw_name,
            kwargs,
            session_id=deps.session.id,
            trace_id=deps.trace.trace_id,
        )
        safe_res = redact_sensitive_data(res, max_depth=20)
        deps.tool_events.append({"tool": full_name, "args": safe_args, "status": "succeeded", "result": safe_res})
        return json.dumps(safe_res, ensure_ascii=False)[:6000]

    _mcp_handler.__name__ = full_name
    return _mcp_handler


def _register_platform_tools(
    toolset: FunctionToolset[AgentRunDeps], allowed_tool_names: list[str], schema_docs: list[str]
) -> None:
    for name in allowed_tool_names:
        spec = PLATFORM_TOOLS.get(name)
        if spec is None:
            continue
        schema_docs.append(f"{spec.name}: {spec.description} {json.dumps(spec.json_schema, ensure_ascii=False)}")
        toolset.add_tool(
            Tool.from_schema(
                function=_make_platform_handler(name, spec),
                name=spec.name,
                description=spec.description,
                json_schema=spec.json_schema,
                takes_ctx=True,
                sequential=True,
            )
        )


def _register_mcp_server_tools(
    toolset: FunctionToolset[AgentRunDeps], srv: McpServer, schema_docs: list[str], access: str = "all",
) -> None:
    disabled = set(srv.disabled_tools or [])
    allowed = set(srv.allowed_tools or [])
    for t_meta in srv.discovered_tools or []:
        if not isinstance(t_meta, dict) or not t_meta.get("name"):
            continue
        raw_name = str(t_meta["name"])
        if raw_name in disabled or (allowed and raw_name not in allowed) or not mcp_tool_visible(t_meta, access):
            continue
        local_policy = (srv.tool_policies_json or {}).get(raw_name)
        if isinstance(local_policy, dict) and local_policy.get("enabled") is False:
            continue
        requires_approval, risk_level = _resolve_mcp_tool_policy(srv, raw_name, t_meta)
        if access == "read_only" and risk_level != "read_only":
            continue
        mcp_tool_name = f"mcp_{srv.id}_{raw_name}"
        raw_schema = t_meta.get("inputSchema")
        input_schema = raw_schema if isinstance(raw_schema, dict) else {"type": "object", "properties": {}}
        schema_docs.append(f"{mcp_tool_name}: {t_meta.get('description', '')}")
        toolset.add_tool(
            Tool.from_schema(
                function=_make_mcp_handler(
                    srv.id, raw_name, mcp_tool_name, requires_approval=requires_approval, risk_level=risk_level
                ),
                name=mcp_tool_name,
                description=f"[MCP:{srv.name}] {t_meta.get('description') or raw_name}",
                json_schema=input_schema,
                takes_ctx=True,
                sequential=True,
            )
        )


def build_agent_toolset(
    db: Session,
    *,
    project_id: int,
    agent_cfg: AgentConfig,
    allowed_tool_names: list[str],
    include_mcp: bool = True,
    mcp_access: str = "all",
    mcp_ids: list[int] | None = None,
) -> tuple[FunctionToolset[AgentRunDeps], str]:
    """使用 Pydantic AI 原生 FunctionToolset + Tool.from_schema 动态挂载平台工具与 MCP 工具。"""
    toolset: FunctionToolset[AgentRunDeps] = FunctionToolset()
    schema_docs: list[str] = []
    _register_platform_tools(toolset, allowed_tool_names, schema_docs)

    selected_ids = [int(mid) for mid in (agent_cfg.allowed_mcp_ids or []) if str(mid).isdigit()] if mcp_ids is None else mcp_ids
    if include_mcp and selected_ids:
        servers = db.scalars(
            select(McpServer).where(
                McpServer.project_id == project_id,
                McpServer.id.in_(selected_ids),
                McpServer.enabled.is_(True),
            )
        ).all()
        for srv in servers:
            _register_mcp_server_tools(toolset, srv, schema_docs, mcp_access)

    return toolset, "\n".join(schema_docs)
