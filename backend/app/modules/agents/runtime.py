"""唯一 Pydantic AI Agent Runtime（零 LangGraph）。

职责边界：
- 组装受控上下文（系统提示词 + 裁剪后的历史消息 + 按需加载 Skill + 当前用户请求）；
- 统一模型调用入口（OpenAI Compatible / 明确标记的 test_double 测试替身）；
- 绑定 14 个平台原生 Tool，执行前校验权限与有副作用人工审批（绑定 args_hash 与有效期）；
- 输出标准 SSE 流式事件（meta / tool_call / approval_required / delta / done）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentMessage,
    AgentSession,
    AgentSkill,
    ModelConfig,
)
from app.modules.agents.tools import PLATFORM_TOOLS, compute_args_hash


@dataclass
class AgentRunDeps:
    db: Session
    auth: AuthContext
    project_id: int
    session: AgentSession
    agent_cfg: AgentConfig
    trace: TraceRecorder
    tool_events: list[dict[str, Any]]
    pending_approvals: list[dict[str, Any]]
    tool_call_count: int = 0


def trim_history_by_budget(messages: list[AgentMessage], token_budget: int) -> list[dict[str, str]]:
    """按 token_budget 从最新消息向前裁剪历史对话，禁止无条件发送全库对话。"""
    budget = max(token_budget, 200)
    used = 0
    selected: list[dict[str, str]] = []
    for m in reversed(messages):
        est = max(m.token_count, len(m.content) // 2 + 1)
        if used + est > budget and selected:
            break
        selected.append({"role": m.role, "content": m.content})
        used += est
    selected.reverse()
    return selected


def build_pydantic_ai_model(model_cfg: ModelConfig | None):
    """唯一模型适配入口：支持真实 OpenAI Compatible 与明确标记的 test_double。"""
    if model_cfg is None or model_cfg.provider == "test_double":
        # 明确标记的确定性测试替身：用于无外部 API Key 时的工具/审批/SSE 契约验证
        def _test_double_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            user_text = ""
            for msg in reversed(messages):
                for part in msg.parts:
                    if getattr(part, "part_kind", "") == "user-prompt":
                        user_text = str(part.content)
                        break
                if user_text:
                    break

            # 若已经拿到工具返回结果，直接生成汇总回复
            has_tool_return = any(
                getattr(part, "part_kind", "") == "tool-return"
                for msg in messages
                for part in msg.parts
            )
            if has_tool_return:
                tool_summaries = [
                    str(part.content)[:400]
                    for msg in messages
                    for part in msg.parts
                    if getattr(part, "part_kind", "") == "tool-return"
                ]
                return ModelResponse(
                    parts=[
                        TextPart(
                            content=f"[test_double] 已完成工具调用与安全策略检查，结果摘要：\n"
                            + "\n".join(f"- {s}" for s in tool_summaries)
                        )
                    ]
                )

            # 按用户指令触发对应的真实平台 Tool
            lower = user_text.lower()
            if "套件" in user_text or "execute_test_suite" in lower:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="execute_test_suite", args={"suite_id": 1}, tool_call_id="tc_suite_1")]
                )
            if "缺陷" in user_text or "create_defect" in lower:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="create_defect_draft", args={"title": "Agent 发现的接口异常", "severity": "high"}, tool_call_id="tc_bug_1")]
                )
            if "知识" in user_text or "rag" in lower:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="search_knowledge", args={"query": user_text[:60], "top_k": 3}, tool_call_id="tc_rag_1")]
                )
            if "接口" in user_text or "api" in lower:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="query_apis", args={"limit": 10}, tool_call_id="tc_api_1")]
                )
            return ModelResponse(
                parts=[ToolCallPart(tool_name="query_project", args={}, tool_call_id="tc_proj_1")]
            )

        return FunctionModel(_test_double_fn)

    api_key = decrypt_secret(model_cfg.encrypted_api_key) if model_cfg.encrypted_api_key else ""
    if not api_key:
        raise AppError(400, "MODEL_API_KEY_MISSING", f"模型 {model_cfg.name} 未配置有效 API Key")
    provider = OpenAIProvider(base_url=model_cfg.base_url or None, api_key=api_key)
    return OpenAIChatModel(model_cfg.model_id, provider=provider)


def _create_tool_wrapper(tool_name: str):
    spec = PLATFORM_TOOLS[tool_name]

    def _tool_fn(ctx: RunContext[AgentRunDeps], args_json: str = "{}") -> str:
        """动态委托到平台真实业务 Tool，强制校验调用上限、项目隔离与人工审批。"""
        deps = ctx.deps
        if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
            return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False)
        deps.tool_call_count += 1

        try:
            args = json.loads(args_json) if isinstance(args_json, str) else (args_json or {})
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {}

        # 有副作用且需要审批的工具：拦截并创建审批记录（绑定 user/project/tool/args_hash/expires_at）
        if spec.requires_approval and deps.agent_cfg.require_approval_for_side_effects:
            args_hash = compute_args_hash(tool_name, args)
            approval = AgentApproval(
                project_id=deps.project_id,
                session_id=deps.session.id,
                requested_by=deps.auth.user_id,
                tool_name=tool_name,
                operation_summary=f"{spec.description}（参数：{json.dumps(args, ensure_ascii=False)[:120]}）",
                actual_args=args,
                args_hash=args_hash,
                status="pending",
                expires_at=datetime.now(UTC) + timedelta(minutes=30),
            )
            deps.db.add(approval)
            deps.db.flush()
            info = {
                "approval_id": approval.id,
                "tool_name": tool_name,
                "risk_level": spec.risk_level,
                "actual_args": args,
                "args_hash": args_hash,
                "status": "pending",
            }
            deps.pending_approvals.append(info)
            deps.tool_events.append({"tool": tool_name, "args": args, "status": "approval_required", "approval_id": approval.id})
            return json.dumps({"status": "APPROVAL_REQUIRED", "approval": info}, ensure_ascii=False)

        # 只读/无需审批工具：直接调用真实业务 service（自动执行后端 RBAC 校验）
        try:
            result = spec.handler(deps.db, deps.auth, deps.project_id, args)
            deps.tool_events.append({"tool": tool_name, "args": args, "status": "succeeded", "result": result})
            deps.trace.log_event("tool_call", {"tool": tool_name, "status": "succeeded"})
            return json.dumps(result, ensure_ascii=False)[:4000]
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
            deps.tool_events.append({"tool": tool_name, "args": args, "status": "failed", "error": err})
            return json.dumps({"error": err}, ensure_ascii=False)

    _tool_fn.__name__ = tool_name
    _tool_fn.__doc__ = f"{spec.description}。输入 JSON 参数 schema: {json.dumps(spec.json_schema, ensure_ascii=False)}"
    return _tool_fn


def _register_typed_tools(agent: Agent[AgentRunDeps, str], allowed_tool_names: list[str]) -> None:
    """按 Agent 配置将允许的平台 Tool 挂载至 Pydantic AI Agent。"""
    for name in allowed_tool_names:
        if name not in PLATFORM_TOOLS:
            continue
        spec = PLATFORM_TOOLS[name]

        def _make_tool(t_name: str, t_spec):
            def _run(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
                return _create_tool_wrapper(t_name)(ctx, json.dumps(kwargs, ensure_ascii=False))

            _run.__name__ = t_name
            _run.__doc__ = t_spec.description
            return _run

        # 直接使用固定参数包装避免 Pydantic AI 对 **kwargs 的 schema 限制
        def _make_fixed_tool(t_name: str, t_spec):
            if t_name == "query_project":
                def fn(ctx: RunContext[AgentRunDeps]) -> str:
                    return _create_tool_wrapper(t_name)(ctx, "{}")
            elif t_name in {"query_apis", "query_test_cases"}:
                def fn(ctx: RunContext[AgentRunDeps], keyword: str = "", limit: int = 10) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"keyword": keyword or None, "limit": limit}))
            elif t_name == "get_api_definition":
                def fn(ctx: RunContext[AgentRunDeps], api_id: int) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"api_id": api_id}))
            elif t_name == "create_test_case_draft":
                def fn(ctx: RunContext[AgentRunDeps], title: str, case_type: str = "api", priority: str = "P2") -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"title": title, "case_type": case_type, "priority": priority}))
            elif t_name == "execute_test_suite":
                def fn(ctx: RunContext[AgentRunDeps], suite_id: int, environment_id: int | None = None) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"suite_id": suite_id, "environment_id": environment_id}))
            elif t_name == "execute_test_plan":
                def fn(ctx: RunContext[AgentRunDeps], plan_id: int, environment_id: int | None = None) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"plan_id": plan_id, "environment_id": environment_id}))
            elif t_name == "get_run_results":
                def fn(ctx: RunContext[AgentRunDeps], run_id: int) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"run_id": run_id}))
            elif t_name in {"query_reports", "list_jobs"}:
                def fn(ctx: RunContext[AgentRunDeps], limit: int = 10) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"limit": limit}))
            elif t_name == "create_defect_draft":
                def fn(ctx: RunContext[AgentRunDeps], title: str, severity: str = "medium") -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"title": title, "severity": severity}))
            elif t_name == "generate_test_data":
                def fn(ctx: RunContext[AgentRunDeps], tool_name: str = "faker_batch") -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"tool_name": tool_name}))
            elif t_name == "trigger_ci_pipeline":
                def fn(ctx: RunContext[AgentRunDeps], pipeline_id: int, branch: str = "main") -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"pipeline_id": pipeline_id, "branch": branch}))
            elif t_name == "search_knowledge":
                def fn(ctx: RunContext[AgentRunDeps], query: str, top_k: int = 3) -> str:
                    return _create_tool_wrapper(t_name)(ctx, json.dumps({"query": query, "top_k": top_k}))
            else:
                def fn(ctx: RunContext[AgentRunDeps]) -> str:
                    return _create_tool_wrapper(t_name)(ctx, "{}")
            fn.__name__ = t_name
            fn.__doc__ = t_spec.description
            return fn

        agent.tool(_make_fixed_tool(name, spec))


async def run_agent_turn(
    db: Session,
    *,
    auth: AuthContext,
    project_id: int,
    session: AgentSession,
    agent_cfg: AgentConfig,
    model_cfg: ModelConfig | None,
    user_message: str,
    load_skill_slugs: list[str] | None = None,
) -> dict[str, Any]:
    """执行一轮完整的 Pydantic AI Agent 对话，落库消息、工具事件、审批记录与 Trace ID。"""
    if session.status == "cancelled":
        raise AppError(400, "SESSION_CANCELLED", "该会话已取消，无法继续对话")

    # 校验模型真实 Tool Calling 能力
    allowed_tools = list(agent_cfg.allowed_tools or list(PLATFORM_TOOLS.keys()))
    if model_cfg and not model_cfg.supports_tool_calling and allowed_tools:
        raise AppError(400, "MODEL_NO_TOOL_CALLING", f"模型 {model_cfg.name} 未标记支持 Tool Calling，禁止用于需要工具的 Agent")

    # 按需加载 Skill（只加载本次显式指定或会话已选中的 Skill，避免全量注入）
    skill_sections: list[str] = []
    target_slugs = list(dict.fromkeys([*(session.loaded_skills or []), *(load_skill_slugs or [])]))
    if target_slugs:
        skills = db.scalars(
            select(AgentSkill).where(
                AgentSkill.project_id == project_id,
                AgentSkill.slug.in_(target_slugs),
                AgentSkill.enabled.is_(True),
            )
        ).all()
        for sk in skills:
            skill_sections.append(f"## Skill: {sk.name} ({sk.version})\n{sk.markdown_content[:1500]}")
        session.loaded_skills = [sk.slug for sk in skills]

    # 按 token_budget 裁剪历史消息
    history_rows = db.scalars(
        select(AgentMessage).where(AgentMessage.session_id == session.id).order_by(AgentMessage.id.asc())
    ).all()
    trimmed_history = trim_history_by_budget(list(history_rows), agent_cfg.token_budget)

    # 写入用户消息
    user_tokens = max(len(user_message) // 2, 1)
    db.add(AgentMessage(session_id=session.id, role="user", content=user_message, token_count=user_tokens))
    db.flush()

    trace = TraceRecorder(
        name=f"agent.{agent_cfg.slug}",
        user_id=auth.user_id,
        project_id=project_id,
        session_id=session.id,
        agent_id=agent_cfg.id,
    )

    system_prompt = agent_cfg.system_prompt or "你是 AI-Test-Project V2 测试工程助手，严格遵守项目权限边界与审批策略。"
    if skill_sections:
        system_prompt = system_prompt + "\n\n以下为按需加载的领域 Skill：\n" + "\n\n".join(skill_sections)
    if trimmed_history:
        hist_text = "\n".join(f"[{h['role']}]: {h['content'][:300]}" for h in trimmed_history[-6:])
        system_prompt = system_prompt + f"\n\n最近裁剪上下文（预算 {agent_cfg.token_budget} tokens）：\n{hist_text}"

    pydantic_agent: Agent[AgentRunDeps, str] = Agent(deps_type=AgentRunDeps, system_prompt=system_prompt)
    _register_typed_tools(pydantic_agent, allowed_tools)

    deps = AgentRunDeps(
        db=db,
        auth=auth,
        project_id=project_id,
        session=session,
        agent_cfg=agent_cfg,
        trace=trace,
        tool_events=[],
        pending_approvals=[],
    )
    model = build_pydantic_ai_model(model_cfg)
    result = await pydantic_agent.run(user_message, deps=deps, model=model)
    reply_text = str(result.output)
    reply_tokens = max(len(reply_text) // 2, 1)

    assistant_msg = AgentMessage(
        session_id=session.id,
        role="assistant",
        content=reply_text,
        tool_calls_json=deps.tool_events,
        structured_output={"pending_approvals": deps.pending_approvals} if deps.pending_approvals else None,
        trace_id=trace.trace_id,
        token_count=reply_tokens,
    )
    db.add(assistant_msg)
    session.total_tokens += user_tokens + reply_tokens
    session.last_trace_id = trace.trace_id
    if model_cfg:
        model_cfg.total_tokens_used += user_tokens + reply_tokens
        model_cfg.total_cost_usd += round(
            (user_tokens / 1000.0) * model_cfg.input_price_per_1k + (reply_tokens / 1000.0) * model_cfg.output_price_per_1k,
            6,
        )
    db.commit()
    db.refresh(assistant_msg)
    return {
        "message_id": assistant_msg.id,
        "session_id": session.id,
        "trace_id": trace.trace_id,
        "reply": reply_text,
        "tool_events": deps.tool_events,
        "pending_approvals": deps.pending_approvals,
        "loaded_skills": session.loaded_skills,
        "total_tokens": session.total_tokens,
    }
