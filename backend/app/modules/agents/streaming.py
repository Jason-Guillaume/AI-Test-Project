"""基于 Pydantic AI 原生 agent.iter() 的实时 SSE 流式执行模块（统一事件信封 v1.0）。"""
from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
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
from app.core.redaction import redact_sensitive_text
from app.modules.agents.event_envelope import build_event_envelope, format_sse_event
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


@dataclass
class _SessionSseEmitter:
    """会话级统一 SSE 信封发射器（维护单调序号与兼容顶层字段）。"""

    project_id: int
    session_id: int
    trace_id: str
    attempt_id: str
    seq: int = 0
    content_seq: int = 0

    def frame(
        self, event_name: str, event_type: str, payload: dict[str, Any], *, compat_fields: dict[str, Any] | None = None
    ) -> str:
        self.seq += 1
        envelope = build_event_envelope(
            event_type=event_type, project_id=self.project_id, session_id=self.session_id, sequence=self.seq,
            attempt_id=self.attempt_id, correlation_id=self.trace_id, trace_id=self.trace_id,
            payload=payload, compat_fields=compat_fields,
        )
        return format_sse_event(event_name, envelope, event_id=self.seq)

    def delta_frame(self, chunk: str, part_index: int) -> str:
        safe = redact_sensitive_text(chunk)
        cseq = self.content_seq
        self.content_seq += 1
        return self.frame(
            "delta",
            "session.message.delta",
            {"delivery_mode": "delta", "delta_text": safe, "part_index": part_index, "content_seq": cseq},
            compat_fields={"text": safe},
        )


async def _stream_model_request_node(
    node: Any, run_ctx: Any, emitter: _SessionSseEmitter, streamed_chunks: list[str]
) -> AsyncIterator[str]:
    async with node.stream(run_ctx) as req_stream:
        async for ev in req_stream:
            if is_session_cancelled(emitter.session_id):
                yield emitter.frame(
                    "error", "stream.error",
                    {"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成", "recoverable": False},
                    compat_fields={"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成"},
                )
                return
            if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart) and ev.part.content:
                streamed_chunks.append(ev.part.content)
                yield emitter.delta_frame(ev.part.content, ev.index)
            elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta) and ev.delta.content_delta:
                streamed_chunks.append(ev.delta.content_delta)
                yield emitter.delta_frame(ev.delta.content_delta, ev.index)


def _extract_tool_error_code(raw_content: Any, outcome: str) -> str | None:
    if isinstance(raw_content, dict) and raw_content.get("error_code"):
        return str(raw_content["error_code"])
    if isinstance(raw_content, str):
        text = raw_content.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and parsed.get("error_code"):
                return str(parsed["error_code"])
    return "TOOL_EXECUTION_FAILED" if outcome in {"failed", "retried"} else None


async def _stream_tool_call_node(node: Any, run_ctx: Any, emitter: _SessionSseEmitter) -> AsyncIterator[str]:
    started_at: dict[str, float] = {}
    async with node.stream(run_ctx) as tool_stream:
        async for ev in tool_stream:
            if isinstance(ev, FunctionToolCallEvent):
                tool_name, call_id, args = ev.part.tool_name, ev.part.tool_call_id, ev.part.args_as_dict()
                started_at[call_id] = time.monotonic()
                tool_source = "mcp" if tool_name.startswith("mcp_") else "platform"
                yield emitter.frame(
                    "tool_call", "tool.started",
                    {"call_id": call_id, "tool_name": tool_name, "tool_source": tool_source, "args_summary": args},
                    compat_fields={"tool": tool_name, "tool_call_id": call_id, "args": args, "status": "started"},
                )
            elif isinstance(ev, FunctionToolResultEvent):
                res_part = ev.part
                tool_name = str(getattr(res_part, "tool_name", "") or "")
                call_id = str(getattr(res_part, "tool_call_id", "") or "")
                tool_source = "mcp" if tool_name.startswith("mcp_") else "platform"
                duration_ms = max(0, round((time.monotonic() - started_at.pop(call_id, time.monotonic())) * 1000))
                error_code = _extract_tool_error_code(
                    getattr(res_part, "content", ""), str(getattr(res_part, "outcome", "success") or "success")
                )
                ev_type = "tool.failed" if error_code else "tool.completed"
                payload: dict[str, Any] = {
                    "call_id": call_id, "tool_name": tool_name, "tool_source": tool_source,
                    "duration_ms": duration_ms, "status": "failed" if error_code else "succeeded",
                }
                if error_code:
                    payload["error_code"] = error_code
                yield emitter.frame(
                    "tool_result", ev_type, payload,
                    compat_fields={"tool": tool_name, "tool_call_id": call_id, "status": "failed" if error_code else "completed", "duration_ms": duration_ms},
                )


def _resolve_stream_final_output(
    deps: AgentRunDeps, output: Any, streamed_chunks: list[str], emitter: _SessionSseEmitter
) -> tuple[str, dict[str, Any] | None, list[str]]:
    extra_events: list[str] = []
    structured_data: dict[str, Any] | None = None
    if isinstance(output, DeferredToolRequests):
        approvals = persist_deferred_approvals(deps, output)
        for ap in approvals:
            extra_events.append(emitter.frame("approval_required", "approval.required", ap, compat_fields=ap))
        reply_text = f"检测到 {len(approvals)} 项有副作用工具操作，已暂停执行并等待人工审批确认。"
        if not streamed_chunks:
            extra_events.append(emitter.delta_frame(reply_text, 0))
    elif isinstance(output, BaseModel):
        structured_data = output.model_dump(mode="json")
        reply_text = json.dumps(structured_data, ensure_ascii=False, indent=2)
        if not streamed_chunks:
            extra_events.append(emitter.delta_frame(reply_text, 0))
    else:
        reply_text = "".join(streamed_chunks) or str(output)
    return reply_text, structured_data, extra_events


def _prepare_stream_deps(
    db: Session, *, auth: AuthContext, organization_id: int, project_id: int,
    user_project_role: str, session: AgentSession, agent_cfg: AgentConfig,
) -> AgentRunDeps:
    trace = TraceRecorder(
        name=f"agent.stream.{agent_cfg.slug}", user_id=auth.user_id, project_id=project_id,
        session_id=session.id, agent_id=agent_cfg.id,
    )
    return AgentRunDeps(
        db=db, auth=auth, project_id=project_id, organization_id=organization_id,
        user_project_role=user_project_role, session=session, agent_cfg=agent_cfg, trace=trace,
        tool_events=[], pending_approvals=[], knowledge_base_ids=role_knowledge_scope(agent_cfg.knowledge_base_ids),
    )


async def _iterate_agent_nodes(
    agent_run: Any, emitter: _SessionSseEmitter, streamed_chunks: list[str]
) -> AsyncIterator[str]:
    async for node in agent_run:
        if is_session_cancelled(emitter.session_id):
            yield emitter.frame(
                "error", "stream.error",
                {"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成", "recoverable": False},
                compat_fields={"code": "SESSION_CANCELLED", "message": "用户已取消当前流式生成"},
            )
            return
        if Agent.is_model_request_node(node):
            async for ev_str in _stream_model_request_node(node, agent_run.ctx, emitter, streamed_chunks):
                yield ev_str
                if is_session_cancelled(emitter.session_id):
                    return
        elif Agent.is_call_tools_node(node):
            async for ev_str in _stream_tool_call_node(node, agent_run.ctx, emitter):
                yield ev_str


def _finalize_and_emit_tail(
    db: Session, *, session: AgentSession, primary_cfg: ModelConfig | None, deps: AgentRunDeps,
    final_res: Any, user_message: str, streamed_chunks: list[str], updated_summary: str,
    budget_plan: Any, emitter: _SessionSseEmitter,
) -> list[str]:
    """落库会话结果并构造尾部事件（审批/结构化/用量/结束帧）。"""
    reply_text, structured_data, frames = _resolve_stream_final_output(deps, final_res.output, streamed_chunks, emitter)
    in_tok, out_tok, usage_source = extract_usage(final_res.usage, user_message, reply_text)
    finalize_turn_persistence(
        db, session=session, model_cfg=primary_cfg, deps=deps,
        all_messages=list(final_res.all_messages()), new_messages=list(final_res.new_messages()),
        reply_text=reply_text, structured_data=structured_data,
        in_tokens=in_tok, out_tokens=out_tok, usage_source=usage_source,
        context_summary=updated_summary, budget_plan=budget_plan,
    )
    usage_payload = {
        "input_tokens": in_tok, "output_tokens": out_tok, "cached_tokens": 0, "reasoning_tokens": 0,
        "total_tokens": in_tok + out_tok, "estimated_cost_usd": 0.0, "actual_billed_cost_usd": None,
        "usage_source": usage_source,
    }
    frames.append(
        emitter.frame(
            "usage", "usage.updated", usage_payload,
            compat_fields={"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok, "source": usage_source},
        )
    )
    frames.append(emitter.frame("done", "stream.done", {"session_id": session.id, "phase": "completed"}, compat_fields={"status": "done"}))
    return frames


async def stream_agent_turn(
    db: Session, *, auth: AuthContext, organization_id: int, project_id: int,
    user_project_role: str = "tester", session: AgentSession, agent_cfg: AgentConfig,
    model_chain: list[ModelConfig], user_message: str,
    load_skill_slugs: list[str] | None = None, structured_output_schema: str = "none",
) -> AsyncIterator[str]:
    """真正的实时 SSE 流式执行：基于 Pydantic AI agent.iter() 逐 Token、逐工具事件推送统一信封。"""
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
    emitter = _SessionSseEmitter(
        project_id=project_id, session_id=session.id, trace_id=deps.trace.trace_id, attempt_id=f"session-{session.id}-att-1"
    )
    meta = {"session_id": session.id, "trace_id": deps.trace.trace_id, "loaded_skills": session.loaded_skills, "context_window": budget_plan.context_window}
    yield emitter.frame("meta", "model.attempt.started", meta, compat_fields=meta)

    primary_cfg = model_chain[0] if model_chain else None
    streamed_chunks: list[str] = []
    try:
        async with pydantic_agent.iter(
            user_message, deps=deps, model=build_pydantic_ai_model(db, primary_cfg),
            message_history=history_messages or None, model_settings=build_model_settings(primary_cfg),
            usage_limits=UsageLimits(request_limit=agent_cfg.max_model_calls),
        ) as agent_run:
            async for ev_str in _iterate_agent_nodes(agent_run, emitter, streamed_chunks):
                yield ev_str
                if is_session_cancelled(session.id):
                    return
            final_res = agent_run.result
    except Exception as exc:  # noqa: BLE001
        cls = classify_model_error(exc)
        err = {"code": f"MODEL_{cls.category.upper()}", "message": cls.message, "recoverable": cls.retryable}
        yield emitter.frame("error", "stream.error", err, compat_fields=err)
        return

    assert final_res is not None
    for frame in _finalize_and_emit_tail(
        db, session=session, primary_cfg=primary_cfg, deps=deps, final_res=final_res,
        user_message=user_message, streamed_chunks=streamed_chunks, updated_summary=updated_summary,
        budget_plan=budget_plan, emitter=emitter,
    ):
        yield frame
