"""Pydantic AI 原生 FunctionToolset 动态构建器（平台原生工具 + MCP Server 工具）与会话取消信号。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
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
from app.core.redaction import redact_sensitive_data
from app.modules.agents.approval_execution import (
    UncertainToolOutcomeError,
    read_persisted_approval_receipt,
    record_approval_execution_receipt,
)
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.models import AgentConfig, AgentSession, McpServer
from app.modules.agents.tool_permission import mcp_tool_visible
from app.modules.agents.tool_registry import (
    PLATFORM_TOOLS,
    ToolSpec,
    build_tool_event_meta,
    classify_tool_error,
    emit_live_tool_event,
    emit_terminal_tool_event,
    execute_platform_tool,
    summarize_tool_payload,
)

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
    on_event: Callable[[str, dict[str, Any]], None] | None = None
    attempt_id: str | None = None
    emitted_tool_call_ids: set[str] = field(default_factory=set)


def _resolve_call_id(ctx: RunContext[AgentRunDeps], tool_name: str) -> str:
    cid = str(getattr(ctx, "tool_call_id", "") or "").strip()
    return cid or f"tc_{tool_name}_{uuid.uuid4().hex[:10]}"


def _approved_meta(ctx: RunContext[AgentRunDeps]) -> tuple[int | None, str, str, bool]:
    meta = getattr(ctx, "tool_call_metadata", None) or {}
    if not isinstance(meta, dict) or not meta.get("approval_id"):
        return None, "", "", False
    return int(meta["approval_id"]), str(meta.get("operation_id") or ""), str(meta.get("claim_token") or ""), bool(meta.get("supports_idempotency"))


def _approval_denied_meta(ctx: RunContext[AgentRunDeps]) -> bool:
    meta = getattr(ctx, "tool_call_metadata", None) or {}
    return isinstance(meta, dict) and (bool(meta.get("approval_denied")) or meta.get("decision") in {"rejected", "denied"})


def _replay_prior_receipt(approval_id: int | None, operation_id: str) -> str | None:
    if approval_id is None:
        return None
    prior = read_persisted_approval_receipt(approval_id)
    if prior is None:
        return None
    if prior["status"] == "executed":
        return json.dumps(prior.get("execution_result") or prior["receipt"].get("result") or {}, ensure_ascii=False)[:6000]
    if prior["status"] == "uncertain":
        raise UncertainToolOutcomeError(approval_id, operation_id, str(prior["receipt"].get("error") or "前序执行结果不确定"))
    return json.dumps({"error": str(prior["receipt"].get("error") or "审批执行已确认失败")}, ensure_ascii=False)


def _handle_approved_tool_error(
    exc: Exception, *, deps: AgentRunDeps, meta: dict[str, Any], args_summary: dict[str, Any],
    duration_ms: int, timeout_seconds: int, approved: tuple[int | None, str, str, bool],
) -> str:
    approval_id, operation_id, claim_token, supports_idem = approved
    ev_type, err_code, err = classify_tool_error(exc)
    status_val = "timeout" if ev_type == "tool.timeout" else "failed"
    payload = {
        **meta, "status": status_val, "duration_ms": duration_ms, "error_code": err_code, "error_message": err,
        **({"timeout_seconds": timeout_seconds} if ev_type == "tool.timeout" else {}),
    }
    if approval_id is not None:
        is_confirmed_fail = isinstance(exc, jsonschema.ValidationError) or (
            isinstance(exc, AppError) and exc.status_code in {400, 403, 404, 409, 422}
        )
        outcome = "failed" if is_confirmed_fail else "uncertain"
        record_approval_execution_receipt(
            approval_id, claim_token=claim_token, outcome=outcome, error=err, supports_idempotency=supports_idem, db=deps.db
        )
        if outcome == "uncertain":
            emit_terminal_tool_event(deps.on_event, deps.emitted_tool_call_ids, meta["call_id"], ev_type, payload)
            raise UncertainToolOutcomeError(approval_id, operation_id, err) from exc
    live_emitted = emit_terminal_tool_event(deps.on_event, deps.emitted_tool_call_ids, meta["call_id"], ev_type, payload)
    deps.tool_events.append({
        "call_id": meta["call_id"], "tool": meta["tool_name"], "tool_source": meta["tool_source"],
        "args": args_summary, "status": status_val, "duration_ms": duration_ms,
        "error_code": err_code, "error": err, "approval_state": meta["approval_state"], "live_emitted": live_emitted,
    })
    return json.dumps({"error": err, "error_code": err_code}, ensure_ascii=False)


def _validate_platform_tool_scope(deps: AgentRunDeps, t_name: str, t_spec: ToolSpec, kwargs: dict[str, Any]) -> None:
    jsonschema.validate(kwargs, t_spec.json_schema)
    if t_name == "load_skill_content" and deps.skill_scope is not None and kwargs.get("slug") not in deps.skill_scope:
        raise AppError(403, "SKILL_SCOPE_DENIED", "该 Skill 超出当前节点授权范围")
    if t_name == "search_knowledge":
        _enforce_knowledge_tool_scope(deps, kwargs)
def role_knowledge_scope(agent_base_ids: list[int] | None) -> tuple[int | None, ...]:
    """把角色知识库白名单转换为工具授权范围：未配置白名单表示项目内授权知识库不限。"""
    ids = [int(v) for v in agent_base_ids or [] if isinstance(v, int)]
    return tuple(dict.fromkeys(ids)) if ids else (None,)
def _enforce_knowledge_tool_scope(deps: AgentRunDeps, kwargs: dict[str, Any]) -> None:
    """模型发起的检索只能落在服务端解析的授权范围内：空范围拒绝，受限范围只允许子集，绝不退化为全部知识库。"""
    scope = deps.knowledge_base_ids
    if scope is None:
        raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "当前会话未解析知识库授权范围")
    if not scope:
        raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "当前角色无可检索的知识库")
    requested = [kwargs["knowledge_base_id"]] if kwargs.get("knowledge_base_id") is not None else []
    requested += [int(v) for v in kwargs.get("knowledge_base_ids") or []]
    agent_cfg = getattr(deps, "agent_cfg", None)
    exec_policy = getattr(agent_cfg, "execution_policy_json", None) if agent_cfg is not None else None
    if None in scope:
        if isinstance(exec_policy, dict):
            kwargs.setdefault("_agent_policy", exec_policy)
        return
    allowed = [int(v) for v in scope if v is not None]
    if any(v not in allowed for v in requested):
        raise AppError(403, "KNOWLEDGE_SCOPE_DENIED", "请求的知识库超出授权范围")
    chosen = list(dict.fromkeys(requested)) or allowed
    kwargs["knowledge_base_id"] = chosen[0] if len(chosen) == 1 else None
    kwargs["knowledge_base_ids"] = chosen if len(chosen) > 1 else None
    if isinstance(exec_policy, dict):
        kwargs.setdefault("_agent_policy", exec_policy)


def _record_tool_success(
    deps: AgentRunDeps, *, meta: dict[str, Any], args_summary: dict[str, Any], safe_result: Any, duration_ms: int,
    approved: tuple[int | None, str, str, bool], provider_receipt: dict[str, Any] | None = None,
) -> str:
    approval_id, operation_id, claim_token, supports_idem = approved
    if approval_id is not None:
        record_approval_execution_receipt(
            approval_id, claim_token=claim_token, outcome="executed",
            result=safe_result if isinstance(safe_result, dict) else {"value": safe_result},
            provider_receipt=provider_receipt, supports_idempotency=supports_idem, db=deps.db,
        )
    result_summary = summarize_tool_payload(safe_result)
    payload = {**meta, "status": "succeeded", "duration_ms": duration_ms, "result_summary": result_summary}
    if meta.get("tool_name") == "search_knowledge" and isinstance(safe_result, dict) and "summary_routing_trace" in safe_result:
        payload["summary_routing"] = safe_result["summary_routing_trace"]
    live_emitted = emit_terminal_tool_event(deps.on_event, deps.emitted_tool_call_ids, meta["call_id"], "tool.completed", payload)
    deps.tool_events.append({
        "call_id": meta["call_id"], "tool": meta["tool_name"], "tool_source": meta["tool_source"],
        "args": args_summary, "status": "succeeded", "duration_ms": duration_ms, "result": safe_result,
        "result_summary": result_summary, "operation_id": operation_id,
        "approval_state": meta["approval_state"], "live_emitted": live_emitted,
    })
    deps.trace.log_event("tool_call", {"tool": meta["tool_name"], "call_id": meta["call_id"], "status": "succeeded", "duration_ms": duration_ms, "operation_id": operation_id})
    return json.dumps(safe_result, ensure_ascii=False)[:6000]


def _prepare_tool_invocation(
    ctx: RunContext[AgentRunDeps], *, tool_name: str, tool_source: str,
    requires_approval: bool, approval_metadata: dict[str, Any], mcp_server_id: int | None = None,
) -> tuple[str | None, dict[str, Any], tuple[int | None, str, str, bool]]:
    """统一执行工具前置守卫（取消态、次数上限、审批拒绝/挂起、幂等回执重放）。"""
    deps = ctx.deps
    if deps.check_session_cancellation and (is_session_cancelled(deps.session.id) or deps.session.status == "cancelled"):
        raise AppError(400, "SESSION_CANCELLED", "会话已取消，终止工具执行")
    if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
        return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False), {}, (None, "", "", False)
    deps.tool_call_count += 1
    call_id = _resolve_call_id(ctx, tool_name)
    if _approval_denied_meta(ctx):
        denied_meta = build_tool_event_meta(
            call_id=call_id, tool_name=tool_name, tool_source=tool_source,
            approval_state="denied", mcp_server_id=mcp_server_id, attempt_id=deps.attempt_id,
        )
        emit_terminal_tool_event(deps.on_event, deps.emitted_tool_call_ids, call_id, "tool.failed", {
            **denied_meta, "status": "failed", "duration_ms": 0, "error_code": "APPROVAL_DENIED", "error_message": "人工审批已拒绝该工具调用",
        })
        return json.dumps({"error": "人工审批已拒绝该工具调用", "error_code": "APPROVAL_DENIED"}, ensure_ascii=False), denied_meta, (None, "", "", False)
    if requires_approval and deps.agent_cfg.require_approval_for_side_effects and not ctx.tool_call_approved:
        raise ApprovalRequired(metadata={"call_id": call_id, "approval_state": "pending", **approval_metadata})
    approved = _approved_meta(ctx)
    replayed = _replay_prior_receipt(approved[0], approved[1])
    approval_state = "executed" if (approved[0] is not None or ctx.tool_call_approved) else "not_required"
    meta = build_tool_event_meta(
        call_id=call_id, tool_name=tool_name, tool_source=tool_source, approval_state=approval_state,
        operation_id=approved[1], mcp_server_id=mcp_server_id, attempt_id=deps.attempt_id,
    )
    return replayed, meta, approved


def _make_platform_handler(t_name: str, t_spec: ToolSpec):
    def _handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
        deps = ctx.deps
        short, meta, approved = _prepare_tool_invocation(
            ctx, tool_name=t_name, tool_source="platform", requires_approval=t_spec.requires_approval,
            approval_metadata={"tool_name": t_name, "risk_level": t_spec.risk_level, "permission": t_spec.permission, "description": t_spec.description},
        )
        if short is not None:
            return short
        args_summary = summarize_tool_payload(kwargs)
        started = time.perf_counter()
        emit_live_tool_event(deps.on_event, "tool.started", {**meta, "args_summary": args_summary})
        try:
            _validate_platform_tool_scope(deps, t_name, t_spec, kwargs)
            result = execute_platform_tool(
                deps.db, deps.auth, deps.project_id, t_name, kwargs,
                session_id=deps.session.id, approval_id=approved[0], operation_id=approved[1], trace_id=deps.trace.trace_id,
            )
            safe_result = redact_sensitive_data(result, max_depth=20)
            return _record_tool_success(
                deps, meta=meta, args_summary=args_summary, safe_result=safe_result,
                duration_ms=max(0, round((time.perf_counter() - started) * 1000)), approved=approved,
            )
        except UncertainToolOutcomeError:
            raise
        except Exception as exc:  # noqa: BLE001
            return _handle_approved_tool_error(
                exc, deps=deps, meta=meta, args_summary=args_summary,
                duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
                timeout_seconds=t_spec.timeout_seconds, approved=approved,
            )

    _handler.__name__ = t_name
    return _handler


def resolve_mcp_tool_policy(srv: McpServer, raw_name: str, t_meta: dict[str, Any]) -> tuple[bool, str, int]:
    """结合本地逐工具风险策略与外部 advisory annotations 判定是否需要审批及超时时间。"""
    local_policy = (srv.tool_policies_json or {}).get(raw_name)
    if isinstance(local_policy, dict):
        risk = str(local_policy.get("risk_level") or "side_effect_high")
        timeout_sec = min(max(int(local_policy.get("timeout_seconds") or 30), 1), 300)
        if "requires_approval" in local_policy:
            return bool(local_policy["requires_approval"]), risk, timeout_sec
        return risk != "read_only", risk, timeout_sec
    annotations = t_meta.get("annotations") if isinstance(t_meta.get("annotations"), dict) else {}
    advisory_ro = annotations.get("readOnlyHint") is True and annotations.get("destructiveHint") is not True
    return (not advisory_ro), ("read_only" if advisory_ro else "side_effect_high"), 30


_resolve_mcp_tool_policy = resolve_mcp_tool_policy


def _make_mcp_handler(
    server_id: int, raw_name: str, full_name: str, *, requires_approval: bool, risk_level: str, timeout_seconds: int = 30
):
    async def _mcp_handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
        deps = ctx.deps
        short, meta, approved = _prepare_tool_invocation(
            ctx, tool_name=full_name, tool_source="mcp", requires_approval=requires_approval, mcp_server_id=server_id,
            approval_metadata={
                "tool_source": "mcp", "mcp_server_id": server_id, "tool_name": full_name,
                "raw_tool_name": raw_name, "risk_level": risk_level, "description": f"MCP 工具调用 {raw_name}",
            },
        )
        if short is not None:
            return short
        call_kwargs = dict(kwargs)
        if approved[3] and approved[1] and "idempotency_key" not in call_kwargs:
            call_kwargs["idempotency_key"] = approved[1]
        args_summary = summarize_tool_payload(call_kwargs)
        started = time.perf_counter()
        emit_live_tool_event(deps.on_event, "tool.started", {**meta, "args_summary": args_summary})
        try:
            res = await asyncio.wait_for(
                McpManagerService.call_mcp_tool(
                    deps.db, deps.auth, deps.project_id, server_id, raw_name, call_kwargs,
                    session_id=deps.session.id, trace_id=deps.trace.trace_id,
                ),
                timeout=timeout_seconds,
            )
            safe_res = redact_sensitive_data(res, max_depth=20)
            return _record_tool_success(
                deps, meta=meta, args_summary=args_summary, safe_result=safe_res,
                duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
                approved=approved, provider_receipt={"mcp_server_id": server_id, "raw_tool_name": raw_name},
            )
        except UncertainToolOutcomeError:
            raise
        except Exception as exc:  # noqa: BLE001
            return _handle_approved_tool_error(
                exc, deps=deps, meta=meta, args_summary=args_summary,
                duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
                timeout_seconds=timeout_seconds, approved=approved,
            )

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
        toolset.add_tool(Tool.from_schema(
            function=_make_platform_handler(name, spec), name=spec.name,
            description=spec.description, json_schema=spec.json_schema, takes_ctx=True, sequential=True,
        ))


def _register_mcp_server_tools(
    toolset: FunctionToolset[AgentRunDeps], srv: McpServer, schema_docs: list[str], access: str = "all",
) -> None:
    disabled, allowed = set(srv.disabled_tools or []), set(srv.allowed_tools or [])
    for t_meta in srv.discovered_tools or []:
        if not isinstance(t_meta, dict) or not t_meta.get("name"):
            continue
        raw_name = str(t_meta["name"])
        if raw_name in disabled or (allowed and raw_name not in allowed) or not mcp_tool_visible(t_meta, access):
            continue
        local_policy = (srv.tool_policies_json or {}).get(raw_name)
        if isinstance(local_policy, dict) and local_policy.get("enabled") is False:
            continue
        requires_approval, risk_level, timeout_seconds = _resolve_mcp_tool_policy(srv, raw_name, t_meta)
        if access == "read_only" and risk_level != "read_only":
            continue
        mcp_tool_name = f"mcp_{srv.id}_{raw_name}"
        raw_schema = t_meta.get("inputSchema")
        input_schema = raw_schema if isinstance(raw_schema, dict) else {"type": "object", "properties": {}}
        schema_docs.append(f"{mcp_tool_name}: {t_meta.get('description', '')}")
        toolset.add_tool(Tool.from_schema(
            function=_make_mcp_handler(
                srv.id, raw_name, mcp_tool_name, requires_approval=requires_approval, risk_level=risk_level, timeout_seconds=timeout_seconds
            ),
            name=mcp_tool_name, description=f"[MCP:{srv.name}] {t_meta.get('description') or raw_name}",
            json_schema=input_schema, takes_ctx=True, sequential=True,
        ))


def build_agent_toolset(
    db: Session, *, project_id: int, agent_cfg: AgentConfig, allowed_tool_names: list[str],
    include_mcp: bool = True, mcp_access: str = "all", mcp_ids: list[int] | None = None,
) -> tuple[FunctionToolset[AgentRunDeps], str]:
    """使用 Pydantic AI 原生 FunctionToolset + Tool.from_schema 动态挂载平台工具与 MCP 工具。"""
    toolset: FunctionToolset[AgentRunDeps] = FunctionToolset()
    schema_docs: list[str] = []
    _register_platform_tools(toolset, allowed_tool_names, schema_docs)

    selected_ids = [int(mid) for mid in (agent_cfg.allowed_mcp_ids or []) if str(mid).isdigit()] if mcp_ids is None else mcp_ids
    if include_mcp and selected_ids:
        servers = db.scalars(select(McpServer).where(
            McpServer.project_id == project_id, McpServer.id.in_(selected_ids), McpServer.enabled.is_(True),
        )).all()
        for srv in servers:
            _register_mcp_server_tools(toolset, srv, schema_docs, mcp_access)
    return toolset, "\n".join(schema_docs)
