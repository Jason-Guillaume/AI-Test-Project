"""基于 Pydantic AI 原生 agent.iter() 的实时 SSE 流式执行模块。"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, DeferredToolRequests, UsageLimits
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
)
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.agents.model_center import classify_model_error
from app.modules.agents.models import AgentConfig, AgentSession, ModelConfig
from app.modules.agents.run_persistence import (
    build_model_settings,
    build_pydantic_ai_model,
    build_runtime_context,
    extract_usage,
    finalize_turn_persistence,
    persist_deferred_approvals,
    record_user_message,
)
from app.modules.agents.toolset_builder import (
    AgentRunDeps,
    clear_session_cancelled,
    is_session_cancelled,
    role_knowledge_scope,
)


def _sse_event(event_name: str, payload: dict[str, Any] | str) -> str:
    data = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return f"event: {event_name}\ndata: {data}\n\n"


async def _stream_model_request_node(
    node: Any, run_ctx: Any, session_id: int, streamed_chunks: list[str]
) -> AsyncIterator[str]:
    async with node.stream(run_ctx) as req_stream:
        async for ev in req_stream:
            if is_session_cancelled(session_id):
                yield _sse_event("error", {"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成"})
                return
            if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart) and ev.part.content:
                streamed_chunks.append(ev.part.content)
                yield _sse_event("delta", {"text": ev.part.content})
            elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta) and ev.delta.content_delta:
                streamed_chunks.append(ev.delta.content_delta)
                yield _sse_event("delta", {"text": ev.delta.content_delta})


async def _stream_tool_call_node(node: Any, run_ctx: Any) -> AsyncIterator[str]:
    async with node.stream(run_ctx) as tool_stream:
        async for ev in tool_stream:
            if isinstance(ev, FunctionToolCallEvent):
                yield _sse_event(
                    "tool_call",
                    {
                        "tool": ev.part.tool_name,
                        "tool_call_id": ev.part.tool_call_id,
                        "args": ev.part.args_as_dict(),
                        "status": "started",
                    },
                )
            elif isinstance(ev, FunctionToolResultEvent):
                res_part = ev.part
                yield _sse_event(
                    "tool_result",
                    {
                        "tool": getattr(res_part, "tool_name", ""),
                        "tool_call_id": getattr(res_part, "tool_call_id", ""),
                        "status": "completed",
                    },
                )


def _resolve_stream_final_output(
    deps: AgentRunDeps, output: Any, streamed_chunks: list[str]
) -> tuple[str, dict[str, Any] | None, list[str]]:
    extra_events: list[str] = []
    structured_data: dict[str, Any] | None = None
    if isinstance(output, DeferredToolRequests):
        approvals = persist_deferred_approvals(deps, output)
        for ap in approvals:
            extra_events.append(_sse_event("approval_required", ap))
        reply_text = f"检测到 {len(approvals)} 项有副作用工具操作，已暂停执行并等待人工审批确认。"
        if not streamed_chunks:
            extra_events.append(_sse_event("delta", {"text": reply_text}))
    elif isinstance(output, BaseModel):
        structured_data = output.model_dump(mode="json")
        reply_text = json.dumps(structured_data, ensure_ascii=False, indent=2)
        if not streamed_chunks:
            extra_events.append(_sse_event("delta", {"text": reply_text}))
    else:
        reply_text = "".join(streamed_chunks) or str(output)
    return reply_text, structured_data, extra_events


def _prepare_stream_deps(
    db: Session,
    *,
    auth: AuthContext,
    organization_id: int,
    project_id: int,
    user_project_role: str,
    session: AgentSession,
    agent_cfg: AgentConfig,
) -> AgentRunDeps:
    trace = TraceRecorder(
        name=f"agent.stream.{agent_cfg.slug}",
        user_id=auth.user_id,
        project_id=project_id,
        session_id=session.id,
        agent_id=agent_cfg.id,
    )
    return AgentRunDeps(
        db=db,
        auth=auth,
        project_id=project_id,
        organization_id=organization_id,
        user_project_role=user_project_role,
        session=session,
        agent_cfg=agent_cfg,
        trace=trace,
        tool_events=[],
        pending_approvals=[],
        knowledge_base_ids=role_knowledge_scope(agent_cfg.knowledge_base_ids),
    )


async def _iterate_agent_nodes(agent_run: Any, session_id: int, streamed_chunks: list[str]) -> AsyncIterator[str]:
    async for node in agent_run:
        if is_session_cancelled(session_id):
            yield _sse_event("error", {"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成"})
            return
        if Agent.is_model_request_node(node):
            async for ev_str in _stream_model_request_node(node, agent_run.ctx, session_id, streamed_chunks):
                yield ev_str
                if is_session_cancelled(session_id):
                    return
        elif Agent.is_call_tools_node(node):
            async for ev_str in _stream_tool_call_node(node, agent_run.ctx):
                yield ev_str


async def stream_agent_turn(
    db: Session,
    *,
    auth: AuthContext,
    organization_id: int,
    project_id: int,
    user_project_role: str = "tester",
    session: AgentSession,
    agent_cfg: AgentConfig,
    model_chain: list[ModelConfig],
    user_message: str,
    load_skill_slugs: list[str] | None = None,
    structured_output_schema: str = "none",
) -> AsyncIterator[str]:
    """真正的实时 SSE 流式执行：基于 Pydantic AI agent.iter() 逐 Token、逐工具事件实时推送。"""
    if session.status in {"cancelled", "archived"}:
        raise AppError(400, "SESSION_NOT_ACTIVE", f"会话状态为 {session.status}，无法继续对话")

    clear_session_cancelled(session.id)
    pydantic_agent, history_messages, updated_summary, budget_plan = build_runtime_context(
        db, auth=auth, organization_id=organization_id, project_id=project_id,
        user_project_role=user_project_role, session=session, agent_cfg=agent_cfg,
        model_chain=model_chain, load_skill_slugs=load_skill_slugs,
        require_streaming=True, structured_output_schema=structured_output_schema,
    )
    record_user_message(db, session.id, user_message)
    deps = _prepare_stream_deps(
        db, auth=auth, organization_id=organization_id, project_id=project_id,
        user_project_role=user_project_role, session=session, agent_cfg=agent_cfg,
    )
    yield _sse_event(
        "meta",
        {"session_id": session.id, "trace_id": deps.trace.trace_id, "loaded_skills": session.loaded_skills, "context_window": budget_plan.context_window},
    )

    primary_cfg = model_chain[0] if model_chain else None
    streamed_chunks: list[str] = []
    try:
        async with pydantic_agent.iter(
            user_message, deps=deps, model=build_pydantic_ai_model(db, primary_cfg),
            message_history=history_messages or None, model_settings=build_model_settings(primary_cfg),
            usage_limits=UsageLimits(request_limit=agent_cfg.max_model_calls),
        ) as agent_run:
            async for ev_str in _iterate_agent_nodes(agent_run, session.id, streamed_chunks):
                yield ev_str
                if is_session_cancelled(session.id):
                    return
            final_res = agent_run.result
    except Exception as exc:  # noqa: BLE001
        cls = classify_model_error(exc)
        yield _sse_event("error", {"code": f"MODEL_{cls.category.upper()}", "message": cls.message})
        return

    assert final_res is not None
    reply_text, structured_data, extra_events = _resolve_stream_final_output(deps, final_res.output, streamed_chunks)
    for ev_str in extra_events:
        yield ev_str

    in_tok, out_tok, usage_source = extract_usage(final_res.usage, user_message, reply_text)
    finalize_turn_persistence(
        db, session=session, model_cfg=primary_cfg, deps=deps,
        all_messages=list(final_res.all_messages()), new_messages=list(final_res.new_messages()),
        reply_text=reply_text, structured_data=structured_data,
        in_tokens=in_tok, out_tokens=out_tok, usage_source=usage_source,
        context_summary=updated_summary, budget_plan=budget_plan,
    )
    yield _sse_event(
        "usage", {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok, "source": usage_source}
    )
    yield _sse_event("done", "[DONE]")
