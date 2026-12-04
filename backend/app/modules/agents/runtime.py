"""唯一 Pydantic AI Agent Runtime（零 LangGraph）。

职责边界：
- 完全基于 Pydantic AI 官方原生能力：FunctionToolset、Tool.from_schema、ModelMessagesTypeAdapter、
  DeferredToolRequests / ApprovalRequired、UsageLimits、ModelSettings、RunUsage 与 agent.iter() 真流式；
- 支持模型路由与降级链（OpenAI Compatible / Anthropic / 明确标记的受控 test_double）；
- 按职责拆分为 toolset_builder、run_persistence、streaming、test_doubles，本模块保持全部原有导出符号向后兼容。
"""
from __future__ import annotations

import json
from typing import Any

from opentelemetry import trace as otel_trace
from pydantic import BaseModel
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, UsageLimits
from pydantic_ai.messages import ModelMessage
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.agents.context_manager import trim_history_by_budget  # noqa: F401 - 兼容导出
from app.modules.agents.model_center import classify_model_error
from app.modules.agents.models import AgentConfig, AgentSession, ModelConfig
from app.modules.agents.run_persistence import (
    STRUCTURED_OUTPUT_TYPES,
    StructuredDefectAnalysisOutput,
    StructuredTestCaseDraft,
    StructuredTestCasesOutput,
    StructuredTestPoint,
    StructuredTestPointsOutput,
    build_model_settings,
    build_pydantic_ai_model,
    build_runtime_context,
    extract_usage,
    finalize_turn_persistence,
    persist_deferred_approvals,
    record_user_message,
)
from app.modules.agents.streaming import stream_agent_turn
from app.modules.agents.test_doubles import build_test_double_model
from app.modules.agents.toolset_builder import (
    AgentRunDeps,
    build_agent_toolset,
    clear_session_cancelled,
    mark_session_cancelled,
    role_knowledge_scope,
)
from app.modules.execution.service import ExecutionService

_TRACER = otel_trace.get_tracer("ai_test_project.agent_runtime")

__all__ = [
    "AgentRunDeps",
    "STRUCTURED_OUTPUT_TYPES",
    "StructuredDefectAnalysisOutput",
    "StructuredTestCaseDraft",
    "StructuredTestCasesOutput",
    "StructuredTestPoint",
    "StructuredTestPointsOutput",
    "build_agent_toolset",
    "build_pydantic_ai_model",
    "build_test_double_model",
    "clear_session_cancelled",
    "mark_session_cancelled",
    "run_agent_turn",
    "stream_agent_turn",
    "trim_history_by_budget",
]


async def _execute_with_model_fallback(
    db: Session,
    *,
    pydantic_agent: Agent[AgentRunDeps, Any],
    deps: AgentRunDeps,
    candidates: list[ModelConfig | None],
    user_message: str | None,
    history_messages: list[ModelMessage],
    deferred_tool_results: DeferredToolResults | None,
) -> tuple[Any, ModelConfig | None]:
    last_exc: Exception | None = None
    with _TRACER.start_as_current_span(f"agent.run.{deps.agent_cfg.slug}") as span:
        span.set_attribute("agent.session_id", deps.session.id)
        span.set_attribute("agent.project_id", deps.project_id)
        for m_cfg in candidates:
            try:
                model = build_pydantic_ai_model(db, m_cfg)
                result = await pydantic_agent.run(
                    user_message,
                    deps=deps,
                    model=model,
                    message_history=history_messages or None,
                    deferred_tool_results=deferred_tool_results,
                    model_settings=build_model_settings(m_cfg),
                    usage_limits=UsageLimits(request_limit=deps.agent_cfg.max_model_calls),
                )
                return result, m_cfg
            except AppError:
                raise
            except Exception as exc:  # noqa: BLE001
                cls = classify_model_error(exc)
                last_exc = exc
                deps.trace.log_event(
                    "model_fallback", {"category": cls.category, "model": m_cfg.name if m_cfg else "test_double"}
                )
                if not cls.fallback_eligible:
                    break
    raise last_exc or RuntimeError("未知模型调用错误")


def _resolve_turn_output(deps: AgentRunDeps, output: Any) -> tuple[str, dict[str, Any] | None]:
    if isinstance(output, DeferredToolRequests):
        persist_deferred_approvals(deps, output)
        return f"检测到 {len(deps.pending_approvals)} 项有副作用工具操作，已暂停执行并等待人工审批确认。", None
    if isinstance(output, BaseModel):
        structured_data = output.model_dump(mode="json")
        return json.dumps(structured_data, ensure_ascii=False, indent=2), structured_data
    return str(output), None


def _create_turn_deps(
    db: Session,
    *,
    auth: AuthContext,
    organization_id: int,
    project_id: int,
    user_project_role: str,
    session: AgentSession,
    agent_cfg: AgentConfig,
    job_id: int | None,
) -> AgentRunDeps:
    trace = TraceRecorder(
        name=f"agent.{agent_cfg.slug}",
        user_id=auth.user_id,
        project_id=project_id,
        session_id=session.id,
        agent_id=agent_cfg.id,
        job_id=job_id,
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


def _format_turn_response(
    *,
    assistant_msg_id: int,
    session: AgentSession,
    deps: AgentRunDeps,
    job_id: int | None,
    active_model_cfg: ModelConfig | None,
    reply_text: str,
    structured_data: dict[str, Any] | None,
    in_tok: int,
    out_tok: int,
    usage_source: str,
    budget_plan: Any,
) -> dict[str, Any]:
    return {
        "message_id": assistant_msg_id,
        "session_id": session.id,
        "session_status": session.status,
        "trace_id": deps.trace.trace_id,
        "job_id": job_id,
        "model_used": active_model_cfg.name if active_model_cfg else "test_double",
        "reply": reply_text,
        "structured_output": structured_data,
        "tool_events": deps.tool_events,
        "pending_approvals": deps.pending_approvals,
        "loaded_skills": session.loaded_skills,
        "usage": {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "source": usage_source,
        },
        "context_budget": {
            "context_window": budget_plan.context_window,
            "history_budget": budget_plan.history_budget,
            "output_reserve_tokens": budget_plan.output_reserve_tokens,
            "compacted_turns": budget_plan.compacted_turns,
        },
        "total_tokens": session.total_tokens,
    }


def _maybe_create_turn_job(
    db: Session, *, submit_as_job: bool, organization_id: int, project_id: int, user_id: int, session_id: int, agent_slug: str
):
    if not submit_as_job:
        return None
    return ExecutionService.create_job(
        db,
        org_id=organization_id,
        project_id=project_id,
        job_type="agent_task",
        user_id=user_id,
        payload={"session_id": session_id, "agent_slug": agent_slug},
    )


async def run_agent_turn(
    db: Session,
    *,
    auth: AuthContext,
    organization_id: int,
    project_id: int,
    user_project_role: str = "tester",
    session: AgentSession,
    agent_cfg: AgentConfig,
    model_chain: list[ModelConfig],
    user_message: str | None,
    load_skill_slugs: list[str] | None = None,
    structured_output_schema: str = "none",
    deferred_tool_results: DeferredToolResults | None = None,
    submit_as_job: bool = False,
) -> dict[str, Any]:
    """执行一轮完整的原生 Pydantic AI 对话（或人工审批后的会话恢复）。"""
    if session.status in {"cancelled", "archived"}:
        raise AppError(400, "SESSION_NOT_ACTIVE", f"会话状态为 {session.status}，无法继续对话")

    clear_session_cancelled(session.id)
    pydantic_agent, history_messages, updated_summary, budget_plan = build_runtime_context(
        db, auth=auth, organization_id=organization_id, project_id=project_id,
        user_project_role=user_project_role, session=session, agent_cfg=agent_cfg,
        model_chain=model_chain, load_skill_slugs=load_skill_slugs,
        require_streaming=False, structured_output_schema=structured_output_schema,
    )
    job = _maybe_create_turn_job(
        db, submit_as_job=submit_as_job, organization_id=organization_id, project_id=project_id,
        user_id=auth.user_id, session_id=session.id, agent_slug=agent_cfg.slug,
    )
    job_id = job.id if job else None
    if user_message is not None:
        record_user_message(db, session.id, user_message, job_id=job_id)

    deps = _create_turn_deps(
        db, auth=auth, organization_id=organization_id, project_id=project_id,
        user_project_role=user_project_role, session=session, agent_cfg=agent_cfg, job_id=job_id,
    )
    try:
        result, active_model_cfg = await _execute_with_model_fallback(
            db, pydantic_agent=pydantic_agent, deps=deps,
            candidates=list(model_chain) if model_chain else [None],
            user_message=user_message, history_messages=history_messages,
            deferred_tool_results=deferred_tool_results,
        )
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        if job:
            ExecutionService.finish_job(db, job, status="failed", error_message=str(exc))
            db.commit()
        cls = classify_model_error(exc)
        raise AppError(502, f"MODEL_{cls.category.upper()}", f"模型执行失败（{cls.category}）：{cls.message}") from exc

    reply_text, structured_data = _resolve_turn_output(deps, result.output)
    in_tok, out_tok, usage_source = extract_usage(result.usage, user_message or "", reply_text)
    if job:
        ExecutionService.finish_job(db, job, status="succeeded")

    assistant_msg = finalize_turn_persistence(
        db, session=session, model_cfg=active_model_cfg, deps=deps,
        all_messages=list(result.all_messages()), new_messages=list(result.new_messages()),
        reply_text=reply_text, structured_data=structured_data,
        in_tokens=in_tok, out_tokens=out_tok, usage_source=usage_source,
        context_summary=updated_summary, budget_plan=budget_plan, job_id=job_id,
    )
    return _format_turn_response(
        assistant_msg_id=assistant_msg.id, session=session, deps=deps, job_id=job_id,
        active_model_cfg=active_model_cfg, reply_text=reply_text, structured_data=structured_data,
        in_tok=in_tok, out_tok=out_tok, usage_source=usage_source, budget_plan=budget_plan,
    )
