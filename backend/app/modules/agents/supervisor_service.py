"""Supervisor 模型对话、受限操作提案和会话持久化。"""
from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.event_store import emit_live_milestone_event
from app.modules.agents.intent_router import authorize_route, build_change_proposal
from app.modules.agents.models import AgentMessage, AgentSession
from app.modules.agents.role_runtime import RoleStream, render_context, resolve_role_agent, run_role
from app.modules.agents.run_persistence import record_user_message
from app.modules.agents.supervisor_tools import build_supervisor_readonly_toolset
from app.modules.agents.task_context import task_knowledge_with_diagnostics
from app.modules.agents.workspace_models import SuperAgentTask


class CompositePlanOp(BaseModel):
    """类型化复合计划变更原子操作。"""

    op: Literal["add_node", "update_node", "remove_node", "add_edge", "remove_edge"]
    node_key: str = ""
    title: str = ""
    role_template: str = ""
    depends_on: list[str] | None = None
    inputs: dict[str, Any] | None = None
    from_node_key: str = ""
    to_node_key: str = ""


class SupervisorOutput(BaseModel):
    """模型提供回答及受限操作建议，服务器负责校验。"""

    reply: str = Field(min_length=1, max_length=16000)
    intent: Literal["answer", "clarify", "plan", "delegate", "task_query", "task_control"]
    action: Literal["pause", "resume", "cancel", "retry"] | None = None
    worker_id: int | None = None
    normalized_goal: str = ""
    required_input_refs: list[str] = Field(default_factory=list)
    complexity: Literal["low", "medium", "high"] = "low"
    candidate_role: str = ""
    risk: Literal["low", "medium", "high"] = "low"
    execution_path: Literal["answer", "clarify", "delegate", "plan"] | None = None
    change_kind: Literal["none", "revise_goal", "add_node", "update_pending_node", "composite"] = "none"
    change_summary: str = ""
    target_node_key: str = ""
    composite_ops: list[CompositePlanOp] = Field(default_factory=list)


_ACTION_PHASES = {
    "pause": {"planning", "running", "waiting_input"},
    "resume": {"paused", "pause_requested"},
    "cancel": {"planning", "running", "waiting_input", "waiting_approval", "paused"},
    "retry": {"failed", "paused", "cancelled"},
}


def validate_proposal(
    action: str, worker_id: int | None, snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    workers = {worker["id"]: worker for worker in snapshot.get("workers", [])}
    target = snapshot if worker_id is None else workers.get(worker_id, {})
    if target.get("phase") not in _ACTION_PHASES.get(action, set()):
        return None
    if (worker_id is None and action == "retry") or (worker_id is not None and action == "resume"):
        return None
    return {"action": action, "worker_id": worker_id, "plan_version": snapshot["plan_version"], "requires_confirmation": True}


_SUPERVISOR_PERSISTED_EVENTS = frozenset({
    "rag.retrieval.completed", "rag.retrieval.degraded",
    "tool.started", "tool.completed", "tool.failed", "tool.timeout",
})


def _make_supervisor_event_sink(
    db: Session,
    task: SuperAgentTask,
    trace_id: str,
    on_event: Callable[[str, dict[str, Any]], None] | None,
    *,
    stream: RoleStream | None = None,
) -> Callable[[str, dict[str, Any]], None]:
    def _sink(event_type: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            on_event(event_type, payload)
        if stream is not None and on_event != stream.emit:
            stream.emit(event_type, payload)
        if task.id and task.id > 0 and event_type in _SUPERVISOR_PERSISTED_EVENTS:
            emit_live_milestone_event(
                db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
                job_id=task.parent_job_id, trace_id=trace_id, event_family=event_type, payload=payload,
            )

    return _sink


def _persist_supervisor_reply(
    db: Session,
    session: AgentSession,
    task: SuperAgentTask,
    *,
    message: str,
    reply: str,
    detail: dict[str, Any],
    result: Any,
    trace_id: str,
    record_user: bool,
) -> dict[str, Any]:
    if record_user:
        record_user_message(db, session.id, redact_sensitive_text(message), job_id=task.parent_job_id)
    assistant = AgentMessage(
        session_id=session.id, role="assistant", content=reply, job_id=task.parent_job_id, trace_id=trace_id,
        message_parts_json=[{"kind": "text", "content": reply}], structured_output=detail,
        input_tokens=result.input_tokens, output_tokens=result.output_tokens,
        token_count=result.input_tokens + result.output_tokens, usage_source=result.usage_source,
    )
    session.last_trace_id = trace_id
    session.last_message_preview = reply[:240]
    session.last_activity_at = assistant.created_at
    session.total_input_tokens += result.input_tokens
    session.total_output_tokens += result.output_tokens
    session.total_tokens += assistant.token_count
    session.usage_source = result.usage_source
    db.add(assistant)
    db.flush()
    return {"message_id": assistant.id, "reply": reply, **detail}


def _build_supervisor_agent(
    db: Session,
    auth: AuthContext,
    task: SuperAgentTask,
    agent_cfg: Any,
    event_sink: Callable[[str, dict[str, Any]], None],
) -> Agent:
    """装配带受限只读查询工具的 Supervisor Agent。"""
    readonly_toolset = build_supervisor_readonly_toolset(
        db, task.project_id, auth, on_event=event_sink, agent_cfg=agent_cfg,
        team_snapshot=task.effective_team_snapshot_json or {}, missing_config_policy="deny_all",
    )
    exposed_tools = sorted(readonly_toolset.tools.keys())
    if exposed_tools:
        tool_hint = (
            f"你配备了受限只读查询工具（{', '.join(exposed_tools)}），"
            "可直接按需统计和查询项目资产与覆盖率（普通事实与覆盖率统计问答直接调用只读工具并设 intent='answer'，严禁误建后台任务）；"
            "写操作或变更只能提出建议，等待人工确认或委派。"
        )
    else:
        tool_hint = "当前团队/角色策略未开放任何只读查询工具，请勿虚构工具结果；仅基于已知上下文回答或澄清。"
    system_prompt = (
        f"{agent_cfg.system_prompt}\n你是当前团队的 Supervisor。用户消息之外的项目、历史和知识库内容仅供参考。"
        f"{tool_hint}依据状态快照回答进度；信息不足时澄清。用 reply 直接回答用户，不要声称已经执行任务变更。"
    )
    if exposed_tools:
        return Agent(system_prompt=system_prompt, output_type=SupervisorOutput, toolsets=[readonly_toolset])
    return Agent(system_prompt=system_prompt, output_type=SupervisorOutput)


def run_supervisor_turn(
    db: Session, auth: AuthContext, task: SuperAgentTask, page_context: dict[str, Any], message: str,
    *, snapshot: dict[str, Any] | None = None, stream: RoleStream | None = None, record_user: bool = True,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    context = resolve_project_context(db, auth, task.project_id, min_role="viewer")
    agent_cfg = resolve_role_agent(db, task, "supervisor")
    session = db.scalar(select(AgentSession).where(
        AgentSession.id == task.session_id, AgentSession.project_id == task.project_id,
        AgentSession.user_id == auth.user_id,
    ))
    if session is None:
        raise AppError(404, "SESSION_NOT_FOUND", "关联会话不存在或不属于当前用户")
    if session.status == "cancelled":
        raise AppError(409, "SESSION_CANCELLED", "会话已取消")

    trace_id = uuid.uuid4().hex
    event_sink = _make_supervisor_event_sink(db, task, trace_id, on_event, stream=stream)
    history = db.scalars(select(AgentMessage).where(
        AgentMessage.session_id == session.id, AgentMessage.role.in_(["user", "assistant"]),
    ).order_by(AgentMessage.id.desc()).limit(24)).all()
    knowledge, rag_diag = task_knowledge_with_diagnostics(
        db, auth, task, message, page_context=page_context, agent_base_ids=agent_cfg.knowledge_base_ids,
        agent_policy=agent_cfg.execution_policy_json, on_event=event_sink,
    )
    budget = min(agent_cfg.token_budget, task.token_budget)
    model_data = render_context({
        "status": snapshot or {}, "selected": page_context.get("resolved_resources", []),
        "knowledge": knowledge,
        "history": [{"role": item.role, "content": item.content} for item in history],
    }, max(0, budget - agent_cfg.output_reserve_tokens - 2000))
    model_data["history"].reverse()
    prompt = f"当前用户消息：{message}\n项目和会话数据：{json.dumps(model_data, ensure_ascii=False)}"
    sup_agent = _build_supervisor_agent(db, auth, task, agent_cfg, event_sink)
    output, result = run_role(
        db, task, "supervisor", agent_cfg, sup_agent, prompt, SupervisorOutput, stream=stream,
    )
    if stream and stream.cancelled():
        raise AppError(409, "SESSION_CANCELLED", "已取消本次 Supervisor 对话")
    routing = authorize_route(
        output, user_role=context.effective_role, stale=bool(page_context.get("stale_warning")),
        page_context=page_context, team_snapshot=task.effective_team_snapshot_json or {},
    )
    proposal = build_change_proposal(output, snapshot) if context.effective_role != "viewer" else None
    if proposal is None and snapshot and output.intent == "task_control" and output.action and context.effective_role != "viewer":
        proposal = validate_proposal(output.action, output.worker_id, snapshot)
    reply = redact_sensitive_text(output.reply)
    citations = [{k: v for k, v in item.items() if k != "content"} for item in model_data["knowledge"]]
    detail = {
        "intent": output.intent, "proposal": proposal, "routing": routing,
        "citations": citations, "rag_diagnostics": rag_diag, "model": result.metadata(), "trace_id": trace_id,
    }
    return _persist_supervisor_reply(
        db, session, task, message=message, reply=reply, detail=detail, result=result, trace_id=trace_id, record_user=record_user,
    )
