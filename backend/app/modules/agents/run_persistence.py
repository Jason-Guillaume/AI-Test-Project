"""Agent 运行上下文组装、结构化输出 Schema、审批落库与消息/Usage 持久化。"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, DeferredToolRequests, ModelSettings
from pydantic_ai.messages import ModelMessage
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.context_manager import (
    ContextBudgetPlan,
    dump_native_messages,
    estimate_tokens_marked,
    extract_message_parts_summary,
    prepare_context_window,
)
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentMessage,
    AgentSession,
    AgentSkill,
    ModelConfig,
)
from app.modules.agents.skill_budget_loader import load_skills_within_budget
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.test_doubles import build_test_double_model
from app.modules.agents.tool_registry import PLATFORM_TOOLS, compute_args_hash, record_tool_execution_log
from app.modules.agents.toolset_builder import AgentRunDeps, build_agent_toolset

# ─── 结构化输出 Schema（供 Pydantic AI 原生 output_type 使用） ───────────────


class StructuredTestPoint(BaseModel):
    dimension: str
    priority: str = "P1"
    point: str


class StructuredTestPointsOutput(BaseModel):
    summary: str
    test_points: list[StructuredTestPoint] = Field(default_factory=list)


class StructuredTestCaseDraft(BaseModel):
    title: str
    case_type: str = "api"
    priority: str = "P1"
    preconditions: str = ""
    expected_result: str = ""


class StructuredTestCasesOutput(BaseModel):
    summary: str
    cases: list[StructuredTestCaseDraft] = Field(default_factory=list)


class StructuredDefectAnalysisOutput(BaseModel):
    root_cause: str
    severity: str = "medium"
    suggested_fix: str = ""
    reproduction_steps: list[str] = Field(default_factory=list)


STRUCTURED_OUTPUT_TYPES: dict[str, type[BaseModel]] = {
    "test_points": StructuredTestPointsOutput,
    "test_cases": StructuredTestCasesOutput,
    "defect_analysis": StructuredDefectAnalysisOutput,
}


def build_pydantic_ai_model(db: Session, model_cfg: ModelConfig | None):
    """唯一模型适配入口：支持 OpenAI Compatible / Anthropic 真实模型与受控 test_double。"""
    if model_cfg is None or model_cfg.provider == "test_double":
        if settings.ENVIRONMENT != "test":
            raise AppError(409, "ROLE_MODEL_REQUIRED", "请在模型中心配置启用的真实对话模型")
        return build_test_double_model()
    return ModelCenterService.build_real_pydantic_model(db, model_cfg)


def build_model_settings(model_cfg: ModelConfig | None) -> ModelSettings | None:
    if model_cfg is None or model_cfg.provider == "test_double":
        return None
    return ModelSettings(
        temperature=model_cfg.temperature,
        top_p=model_cfg.top_p,
        max_tokens=model_cfg.max_output_tokens,
        timeout=float(model_cfg.timeout_seconds),
    )


def assemble_system_prompt(
    db: Session,
    *,
    project_id: int,
    user_role: str,
    session: AgentSession,
    agent_cfg: AgentConfig,
    load_skill_slugs: list[str] | None,
    context_summary: str,
) -> tuple[str, list[str]]:
    """组装受控系统提示词：核心人设 + 轻量 Skill 索引 + 仅按需加载的 Skill 正文 + 长会话摘要与任务状态。"""
    base_prompt = agent_cfg.system_prompt or "你是 AI-Test-Project V2 测试工程助手，严格遵守项目权限边界与审批策略。"
    sections = [base_prompt]

    target_slugs = list(dict.fromkeys([*(session.loaded_skills or []), *(load_skill_slugs or [])]))
    loaded_slugs: list[str] = []
    if target_slugs:
        skills = db.scalars(
            select(AgentSkill).where(
                AgentSkill.project_id == project_id,
                AgentSkill.slug.in_(target_slugs),
                AgentSkill.enabled.is_(True),
            )
        ).all()
        permitted = [sk for sk in skills if SkillManagerService.check_skill_permission(sk, user_role)]
        # 按 Token 总预算加载，裁剪处显式附加提示，禁止固定字符数静默截断
        docs, _events, _summary = load_skills_within_budget(permitted, source="session")
        loaded_slugs.extend(doc["slug"] for doc in docs)
        skill_blocks = [f"### Skill: {doc['name']} (v{doc['version']})\n{doc['content']}" for doc in docs]
        if skill_blocks:
            sections.append("## 已按需加载的领域 Skill\n" + "\n\n".join(skill_blocks))

    index = SkillManagerService.list_skill_index(
        db,
        project_id,
        user_role=user_role,
        agent_slug=agent_cfg.slug,
        allowed_skills=list(agent_cfg.allowed_skills or []),
    )
    unloaded = [item for item in index if item["slug"] not in loaded_slugs]
    if unloaded:
        index_lines = [f"- `{it['slug']}` ({it['name']}): {it['description']}" for it in unloaded[:20]]
        sections.append("## 可按需加载的 Skill 目录（使用 load_skill_content 工具按需读取）\n" + "\n".join(index_lines))

    if context_summary:
        sections.append(f"## 历史长会话压缩摘要\n{context_summary}")
    if session.task_state_json:
        sections.append(
            "## 当前关键任务状态\n" + json.dumps(session.task_state_json, ensure_ascii=False)[:1500]
        )

    return "\n\n".join(sections), loaded_slugs


def build_runtime_context(
    db: Session,
    *,
    auth: AuthContext,
    organization_id: int,
    project_id: int,
    user_project_role: str,
    session: AgentSession,
    agent_cfg: AgentConfig,
    model_chain: list[ModelConfig],
    load_skill_slugs: list[str] | None,
    require_streaming: bool,
    structured_output_schema: str,
) -> tuple[Agent[AgentRunDeps, Any], list[ModelMessage], str, ContextBudgetPlan]:
    """统一校验模型能力、构建 Toolset、准备上下文预算计划与原生 Pydantic AI Agent。"""
    del auth, organization_id
    allowed_tools = list(agent_cfg.allowed_tools or list(PLATFORM_TOOLS.keys()))
    require_tools = bool(allowed_tools)
    require_structured = structured_output_schema in STRUCTURED_OUTPUT_TYPES
    for m_cfg in model_chain:
        ModelCenterService.validate_model_capabilities(
            m_cfg,
            require_tool_calling=require_tools,
            require_streaming=require_streaming,
            require_structured_output=require_structured,
        )

    primary_cfg = model_chain[0] if model_chain else None
    toolset, tool_schemas_text = build_agent_toolset(
        db, project_id=project_id, agent_cfg=agent_cfg, allowed_tool_names=allowed_tools
    )
    system_prompt, loaded_slugs = assemble_system_prompt(
        db,
        project_id=project_id,
        user_role=user_project_role,
        session=session,
        agent_cfg=agent_cfg,
        load_skill_slugs=load_skill_slugs,
        context_summary=session.context_summary or "",
    )
    session.loaded_skills = loaded_slugs
    history_messages, updated_summary, budget_plan = prepare_context_window(
        session,
        agent_cfg,
        primary_cfg,
        system_prompt=system_prompt,
        tool_schemas_text=tool_schemas_text,
    )
    if updated_summary != (session.context_summary or ""):
        system_prompt, _ = assemble_system_prompt(
            db,
            project_id=project_id,
            user_role=user_project_role,
            session=session,
            agent_cfg=agent_cfg,
            load_skill_slugs=load_skill_slugs,
            context_summary=updated_summary,
        )

    output_type: Any = (
        [STRUCTURED_OUTPUT_TYPES[structured_output_schema], DeferredToolRequests]
        if require_structured
        else [str, DeferredToolRequests]
    )
    pydantic_agent: Agent[AgentRunDeps, Any] = Agent(
        deps_type=AgentRunDeps,
        system_prompt=system_prompt,
        output_type=output_type,
        toolsets=[toolset],
    )
    return pydantic_agent, history_messages, updated_summary, budget_plan


def record_user_message(db: Session, session_id: int, user_message: str, *, job_id: int | None = None) -> None:
    db.add(
        AgentMessage(
            session_id=session_id,
            role="user",
            content=user_message,
            message_parts_json=[{"kind": "user_prompt", "content": user_message}],
            job_id=job_id,
            token_count=estimate_tokens_marked(user_message),
            usage_source="estimated",
        )
    )
    db.flush()


def extract_usage(run_usage: Any, fallback_input_text: str, fallback_output_text: str) -> tuple[int, int, str]:
    """优先读取供应商返回的真实 RunUsage；无真实统计时明确标记为 estimated。"""
    in_tok = int(getattr(run_usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(run_usage, "output_tokens", 0) or 0)
    if in_tok > 0 or out_tok > 0:
        return in_tok, out_tok, "provider"
    return estimate_tokens_marked(fallback_input_text), estimate_tokens_marked(fallback_output_text), "estimated"


def persist_deferred_approvals(
    deps: AgentRunDeps,
    deferred: DeferredToolRequests,
) -> list[dict[str, Any]]:
    """将 Pydantic AI 原生 DeferredToolRequests.approvals 持久化为 AgentApproval 审批单。"""
    created: list[dict[str, Any]] = []
    for call in deferred.approvals:
        args = call.args_as_dict()
        spec = PLATFORM_TOOLS.get(call.tool_name)
        desc = spec.description if spec else call.tool_name
        risk = spec.risk_level if spec else "high"
        args_hash = compute_args_hash(call.tool_name, args)
        ap = AgentApproval(
            project_id=deps.project_id,
            session_id=deps.session.id,
            requested_by=deps.auth.user_id,
            tool_call_id=call.tool_call_id,
            tool_name=call.tool_name,
            operation_summary=f"{desc}（参数：{json.dumps(args, ensure_ascii=False)[:120]}）",
            actual_args=args,
            args_hash=args_hash,
            status="pending",
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
        deps.db.add(ap)
        deps.db.flush()
        record_tool_execution_log(
            deps.db,
            project_id=deps.project_id,
            user_id=deps.auth.user_id,
            tool_name=call.tool_name,
            args=args,
            status="approval_required",
            session_id=deps.session.id,
            approval_id=ap.id,
            trace_id=deps.trace.trace_id,
        )
        info = {
            "approval_id": ap.id,
            "tool_call_id": ap.tool_call_id,
            "tool_name": ap.tool_name,
            "risk_level": risk,
            "actual_args": args,
            "args_hash": args_hash,
            "status": "pending",
            "expires_at": ap.expires_at.isoformat(),
        }
        created.append(info)
        deps.pending_approvals.append(info)
        deps.tool_events.append(
            {"tool": ap.tool_name, "tool_call_id": ap.tool_call_id, "args": args, "status": "approval_required", "approval_id": ap.id}
        )
    return created


def finalize_turn_persistence(
    db: Session,
    *,
    session: AgentSession,
    model_cfg: ModelConfig | None,
    deps: AgentRunDeps,
    all_messages: list[ModelMessage],
    new_messages: list[ModelMessage],
    reply_text: str,
    structured_data: dict[str, Any] | None,
    in_tokens: int,
    out_tokens: int,
    usage_source: str,
    context_summary: str,
    budget_plan: ContextBudgetPlan,
    job_id: int | None = None,
) -> AgentMessage:
    """将原生 Pydantic AI 消息历史、分项 Token 统计、摘要、任务状态与助手消息统一落库。"""
    session.pydantic_messages_json = dump_native_messages(all_messages)
    session.context_summary = context_summary
    session.status = "waiting_approval" if deps.pending_approvals else "active"
    session.total_input_tokens += in_tokens
    session.total_output_tokens += out_tokens
    session.total_tokens += in_tokens + out_tokens
    session.usage_source = usage_source
    session.last_trace_id = deps.trace.trace_id
    session.task_state_json = {
        **(session.task_state_json or {}),
        "loaded_skills": session.loaded_skills,
        "pending_approval_ids": [p["approval_id"] for p in deps.pending_approvals],
        "last_tool_count": len(deps.tool_events),
        "last_context_window": budget_plan.context_window,
        "compacted_turns": budget_plan.compacted_turns,
    }

    assistant_msg = AgentMessage(
        session_id=session.id,
        role="assistant",
        content=reply_text,
        message_parts_json=extract_message_parts_summary(new_messages),
        tool_calls_json=deps.tool_events,
        structured_output=structured_data or ({"pending_approvals": deps.pending_approvals} if deps.pending_approvals else None),
        job_id=job_id,
        trace_id=deps.trace.trace_id,
        input_tokens=in_tokens,
        output_tokens=out_tokens,
        token_count=in_tokens + out_tokens,
        usage_source=usage_source,
    )
    db.add(assistant_msg)
    ModelCenterService.record_model_usage(
        model_cfg, input_tokens=in_tokens, output_tokens=out_tokens, usage_source=usage_source
    )
    db.commit()
    db.refresh(assistant_msg)
    return assistant_msg
