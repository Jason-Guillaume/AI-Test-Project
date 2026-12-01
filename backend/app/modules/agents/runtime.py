"""唯一 Pydantic AI Agent Runtime（零 LangGraph）。

职责边界：
- 完全基于 Pydantic AI 官方原生能力：FunctionToolset、Tool.from_schema、ModelMessagesTypeAdapter、
  DeferredToolRequests / ApprovalRequired、UsageLimits、ModelSettings、RunUsage 与 agent.iter() 真流式；
- 支持模型路由与降级链（OpenAI Compatible / Anthropic / 明确标记的受控 test_double）；
- 支持实时 SSE 逐块推送（严禁等待整轮生成完成后再一次性输出）、工具调用事件、结构化输出、
  长任务 Job 关联、会话取消与 OpenTelemetry / Langfuse 可观测追踪。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, AsyncIterator

from opentelemetry import trace as otel_trace
from pydantic import BaseModel, Field
from pydantic_ai import (
    Agent,
    ApprovalRequired,
    DeferredToolRequests,
    DeferredToolResults,
    ModelSettings,
    RunContext,
    UsageLimits,
)
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.agents.context_manager import (
    ContextBudgetPlan,
    dump_native_messages,
    estimate_tokens_marked,
    extract_message_parts_summary,
    prepare_context_window,
    trim_history_by_budget,  # noqa: F401 - 兼容导出
)
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.model_center import ModelCenterService, classify_model_error
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentMessage,
    AgentSession,
    AgentSkill,
    McpServer,
    ModelConfig,
)
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.agents.tool_registry import (
    PLATFORM_TOOLS,
    compute_args_hash,
    execute_platform_tool,
    record_tool_execution_log,
)
from app.modules.execution.service import ExecutionService

_TRACER = otel_trace.get_tracer("ai_test_project.agent_runtime")
# 运行中会话的即时取消标记集合
_CANCELLED_SESSIONS: set[int] = set()


def mark_session_cancelled(session_id: int) -> None:
    """触发运行中会话的即时取消信号。"""
    _CANCELLED_SESSIONS.add(session_id)


def clear_session_cancelled(session_id: int) -> None:
    """清除会话取消信号（用于恢复/新建会话）。"""
    _CANCELLED_SESSIONS.discard(session_id)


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


# ─── 受控 test_double 模型（支持真实多块异步流式与工具调用契约验证） ─────────


def _decide_test_double_action(messages: list[ModelMessage], info: AgentInfo) -> tuple[str, Any]:
    """根据原生 Pydantic AI 消息历史决定受控 test_double 的确定性响应。"""
    user_text = ""
    for msg in reversed(messages):
        for part in msg.parts:
            if getattr(part, "part_kind", "") == "user-prompt":
                user_text = str(part.content)
                break
        if user_text:
            break

    # 若最后一条请求仅包含业务工具返回（不含新一轮用户输入，且非结构化 final_result 回执），直接汇总返回
    last_msg = messages[-1] if messages else None
    has_user_in_last = bool(
        last_msg and any(getattr(p, "part_kind", "") == "user-prompt" for p in last_msg.parts)
    )
    has_recent_tool_return = bool(
        last_msg
        and not has_user_in_last
        and any(
            getattr(p, "part_kind", "") == "tool-return" and getattr(p, "tool_name", "") != "final_result"
            for p in last_msg.parts
        )
    )
    if has_recent_tool_return:
        tool_summaries = [
            f"{getattr(p, 'tool_name', 'tool')}: {str(p.content)[:360]}"
            for p in last_msg.parts
            if getattr(p, "part_kind", "") == "tool-return"
        ]
        # 若请求了结构化输出，直接按目标结构化工具返回
        if info.output_tools:
            out_tool = info.output_tools[0]
            schema_title = str((out_tool.parameters_json_schema or {}).get("title") or out_tool.name)
            return "structured", (out_tool.name, schema_title, user_text)
        reply = (
            "[test_double] 已完成原生工具调用与安全策略检查，结果摘要：\n"
            + "\n".join(f"- {s}" for s in tool_summaries)
        )
        return "text", reply

    available_names = {t.name for t in (info.function_tools or [])}
    lower = user_text.lower()

    # 若请求结构化输出且未指定工具关键字，直接返回结构化输出
    if info.output_tools and "查询" not in user_text and "检索" not in user_text:
        out_tool = info.output_tools[0]
        schema_title = str((out_tool.parameters_json_schema or {}).get("title") or out_tool.name)
        return "structured", (out_tool.name, schema_title, user_text)

    if ("本地流水线" in user_text or "local_pipeline" in lower) and "publish" in lower and "publish_local_pipeline" in available_names:
        return "tool", ("publish_local_pipeline", {"pipeline_id": 1}, "tc_local_pub_1")
    if ("工作区" in user_text or "workspace" in lower) and "inspect_workspace" in available_names:
        return "tool", ("inspect_workspace", {"workspace_path": "."}, "tc_ws_1")
    if ("构建配置" in user_text or "analyze_project_build" in lower) and "analyze_project_build" in available_names:
        return "tool", ("analyze_project_build", {"workspace_path": "."}, "tc_build_1")
    if ("套件" in user_text or "execute_test_suite" in lower) and "execute_test_suite" in available_names:
        return "tool", ("execute_test_suite", {"suite_id": 1}, "tc_suite_1")
    if ("缺陷" in user_text or "create_defect" in lower) and "create_defect_draft" in available_names:
        return "tool", (
            "create_defect_draft",
            {"title": "Agent 发现的接口异常", "severity": "high"},
            "tc_bug_1",
        )
    if ("用例草稿" in user_text or "create_test_case_draft" in lower) and "create_test_case_draft" in available_names:
        return "tool", (
            "create_test_case_draft",
            {"title": "退款接口幂等性校验用例", "case_type": "api", "priority": "P0"},
            "tc_case_1",
        )
    if ("知识" in user_text or "rag" in lower) and "search_knowledge" in available_names:
        return "tool", ("search_knowledge", {"query": user_text[:60], "top_k": 3}, "tc_rag_1")
    if ("接口" in user_text or "api" in lower) and "query_apis" in available_names:
        return "tool", ("query_apis", {"limit": 10}, "tc_api_1")
    if "query_project" in available_names:
        return "tool", ("query_project", {}, "tc_proj_1")
    return "text", f"[test_double] 已收到消息：{user_text[:120]}"


def _build_structured_test_double_args(tool_name: str, user_text: str) -> dict[str, Any]:
    if "TestPoints" in tool_name:
        return {
            "summary": f"针对「{user_text[:40]}」的测试点分析",
            "test_points": [
                {"dimension": "正常流程", "priority": "P0", "point": "合法请求正常完成业务闭环"},
                {"dimension": "权限隔离", "priority": "P0", "point": "跨项目越权请求被 404 拦截"},
            ],
        }
    if "TestCases" in tool_name:
        return {
            "summary": f"针对「{user_text[:40]}」的测试用例草稿",
            "cases": [
                {
                    "title": "主流程正向验证",
                    "case_type": "api",
                    "priority": "P0",
                    "preconditions": "已准备有效测试环境",
                    "expected_result": "返回 200 且核心字段符合契约",
                }
            ],
        }
    return {
        "root_cause": f"基于上下文定位的根因分析：{user_text[:60]}",
        "severity": "high",
        "suggested_fix": "补充入参校验与幂等键保护",
        "reproduction_steps": ["准备测试数据", "调用目标接口", "观察异常返回"],
    }


def build_test_double_model() -> FunctionModel:
    """构建支持真实异步分块流式（stream_function）与工具调用的受控测试替身模型。"""

    def _sync_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        kind, payload = _decide_test_double_action(messages, info)
        if kind == "tool":
            t_name, t_args, t_id = payload
            return ModelResponse(parts=[ToolCallPart(tool_name=t_name, args=t_args, tool_call_id=t_id)])
        if kind == "structured":
            out_name, schema_title, u_text = payload
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=out_name,
                        args=_build_structured_test_double_args(schema_title, u_text),
                        tool_call_id="tc_struct_1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content=str(payload))])

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        kind, payload = _decide_test_double_action(messages, info)
        if kind == "tool":
            t_name, t_args, t_id = payload
            yield {0: DeltaToolCall(name=t_name, json_args=json.dumps(t_args, ensure_ascii=False), tool_call_id=t_id)}
            return
        if kind == "structured":
            out_name, schema_title, u_text = payload
            yield {
                0: DeltaToolCall(
                    name=out_name,
                    json_args=json.dumps(_build_structured_test_double_args(schema_title, u_text), ensure_ascii=False),
                    tool_call_id="tc_struct_1",
                )
            }
            return
        text = str(payload)
        # 真实分块流式输出（每次 16 字符），验证端到端流式增量推送而非整段缓冲
        chunk_size = 16
        for i in range(0, len(text), chunk_size):
            yield text[i : i + chunk_size]
            await asyncio.sleep(0)

    return FunctionModel(_sync_fn, stream_function=_stream_fn)


def build_pydantic_ai_model(db: Session, model_cfg: ModelConfig | None):
    """唯一模型适配入口：支持 OpenAI Compatible / Anthropic 真实模型与受控 test_double。"""
    if model_cfg is None or model_cfg.provider == "test_double":
        return build_test_double_model()
    return ModelCenterService.build_real_pydantic_model(db, model_cfg)


# ─── Pydantic AI 原生 FunctionToolset 构建（平台工具 + MCP 工具） ─────────────


def build_agent_toolset(
    db: Session,
    *,
    project_id: int,
    agent_cfg: AgentConfig,
    allowed_tool_names: list[str],
) -> tuple[FunctionToolset[AgentRunDeps], str]:
    """使用 Pydantic AI 原生 FunctionToolset + Tool.from_schema 动态挂载平台工具与 MCP 工具。"""
    toolset: FunctionToolset[AgentRunDeps] = FunctionToolset()
    schema_docs: list[str] = []

    for name in allowed_tool_names:
        spec = PLATFORM_TOOLS.get(name)
        if spec is None:
            continue
        schema_docs.append(f"{spec.name}: {spec.description} {json.dumps(spec.json_schema, ensure_ascii=False)}")

        def _make_platform_handler(t_name: str, t_spec):
            def _handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
                deps = ctx.deps
                if deps.session.id in _CANCELLED_SESSIONS or deps.session.status == "cancelled":
                    raise AppError(400, "SESSION_CANCELLED", "会话已取消，终止工具执行")
                if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
                    return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False)
                deps.tool_call_count += 1

                # 使用 Pydantic AI 原生 Deferred Tools（ApprovalRequired）拦截有副作用操作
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
                    result = execute_platform_tool(
                        deps.db,
                        deps.auth,
                        deps.project_id,
                        t_name,
                        kwargs,
                        session_id=deps.session.id,
                        trace_id=deps.trace.trace_id,
                    )
                    deps.tool_events.append({"tool": t_name, "args": kwargs, "status": "succeeded", "result": result})
                    deps.trace.log_event("tool_call", {"tool": t_name, "status": "succeeded"})
                    return json.dumps(result, ensure_ascii=False)[:6000]
                except Exception as exc:  # noqa: BLE001
                    err = str(exc)
                    deps.tool_events.append({"tool": t_name, "args": kwargs, "status": "failed", "error": err})
                    return json.dumps({"error": err}, ensure_ascii=False)

            _handler.__name__ = t_name
            return _handler

        toolset.add_tool(
            Tool.from_schema(
                function=_make_platform_handler(name, spec),
                name=spec.name,
                description=spec.description,
                json_schema=spec.json_schema,
                takes_ctx=True,
            )
        )

    # 动态挂载 Agent 绑定的 MCP Server 已发现且启用的工具
    mcp_ids = [int(mid) for mid in (agent_cfg.allowed_mcp_ids or []) if str(mid).isdigit()]
    if mcp_ids:
        servers = db.scalars(
            select(McpServer).where(
                McpServer.project_id == project_id,
                McpServer.id.in_(mcp_ids),
                McpServer.enabled.is_(True),
            )
        ).all()
        for srv in servers:
            disabled = set(srv.disabled_tools or [])
            allowed = set(srv.allowed_tools or [])
            for t_meta in srv.discovered_tools or []:
                if not isinstance(t_meta, dict) or not t_meta.get("name"):
                    continue
                raw_name = str(t_meta["name"])
                if raw_name in disabled or (allowed and raw_name not in allowed):
                    continue
                mcp_tool_name = f"mcp_{srv.id}_{raw_name}"
                input_schema = t_meta.get("inputSchema") if isinstance(t_meta.get("inputSchema"), dict) else {"type": "object", "properties": {}}
                schema_docs.append(f"{mcp_tool_name}: {t_meta.get('description', '')}")

                def _make_mcp_handler(s_id: int, r_name: str, full_name: str):
                    async def _mcp_handler(ctx: RunContext[AgentRunDeps], **kwargs: Any) -> str:
                        deps = ctx.deps
                        if deps.tool_call_count >= deps.agent_cfg.max_tool_calls:
                            return json.dumps({"error": "已达到单次对话最大工具调用次数限制"}, ensure_ascii=False)
                        deps.tool_call_count += 1
                        res = await McpManagerService.call_mcp_tool(
                            deps.db,
                            deps.auth,
                            deps.project_id,
                            s_id,
                            r_name,
                            kwargs,
                            session_id=deps.session.id,
                            trace_id=deps.trace.trace_id,
                        )
                        deps.tool_events.append({"tool": full_name, "args": kwargs, "status": "succeeded", "result": res})
                        return json.dumps(res, ensure_ascii=False)[:6000]

                    _mcp_handler.__name__ = full_name
                    return _mcp_handler

                toolset.add_tool(
                    Tool.from_schema(
                        function=_make_mcp_handler(srv.id, raw_name, mcp_tool_name),
                        name=mcp_tool_name,
                        description=f"[MCP:{srv.name}] {t_meta.get('description') or raw_name}",
                        json_schema=input_schema,
                        takes_ctx=True,
                    )
                )

    return toolset, "\n".join(schema_docs)


def _assemble_system_prompt(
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

    # 1. 仅加载显式请求的或本会话已激活的 Skill（严禁无条件全量注入）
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
        skill_blocks: list[str] = []
        for sk in skills:
            if not SkillManagerService.check_skill_permission(sk, user_role):
                continue
            loaded_slugs.append(sk.slug)
            skill_blocks.append(f"### Skill: {sk.name} (v{sk.version})\n{sk.markdown_content[:3000]}")
        if skill_blocks:
            sections.append("## 已按需加载的领域 Skill\n" + "\n\n".join(skill_blocks))

    # 2. 提供未加载 Skill 的轻量索引（仅名称与描述），供 Agent 通过 load_skill_content 按需加载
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

    # 3. 长会话摘要与关键任务状态保留
    if context_summary:
        sections.append(f"## 历史长会话压缩摘要\n{context_summary}")
    if session.task_state_json:
        sections.append(
            "## 当前关键任务状态\n" + json.dumps(session.task_state_json, ensure_ascii=False)[:1500]
        )

    return "\n\n".join(sections), loaded_slugs


def _extract_usage(run_usage: Any, fallback_input_text: str, fallback_output_text: str) -> tuple[int, int, str]:
    """优先读取供应商返回的真实 RunUsage；无真实统计时明确标记为 estimated。"""
    in_tok = int(getattr(run_usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(run_usage, "output_tokens", 0) or 0)
    if in_tok > 0 or out_tok > 0:
        return in_tok, out_tok, "provider"
    return estimate_tokens_marked(fallback_input_text), estimate_tokens_marked(fallback_output_text), "estimated"


def _persist_deferred_approvals(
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


def _finalize_turn_persistence(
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


def _build_runtime_context(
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
):
    """统一校验模型能力、构建 Toolset、准备上下文预算计划与原生 Pydantic AI Agent。"""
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
    system_prompt, loaded_slugs = _assemble_system_prompt(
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
        system_prompt, _ = _assemble_system_prompt(
            db,
            project_id=project_id,
            user_role=user_project_role,
            session=session,
            agent_cfg=agent_cfg,
            load_skill_slugs=load_skill_slugs,
            context_summary=updated_summary,
        )

    output_type: Any = [STRUCTURED_OUTPUT_TYPES[structured_output_schema], DeferredToolRequests] if require_structured else [str, DeferredToolRequests]
    pydantic_agent: Agent[AgentRunDeps, Any] = Agent(
        deps_type=AgentRunDeps,
        system_prompt=system_prompt,
        output_type=output_type,
        toolsets=[toolset],
    )
    return pydantic_agent, history_messages, updated_summary, budget_plan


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
    pydantic_agent, history_messages, updated_summary, budget_plan = _build_runtime_context(
        db,
        auth=auth,
        organization_id=organization_id,
        project_id=project_id,
        user_project_role=user_project_role,
        session=session,
        agent_cfg=agent_cfg,
        model_chain=model_chain,
        load_skill_slugs=load_skill_slugs,
        require_streaming=False,
        structured_output_schema=structured_output_schema,
    )

    job = None
    if submit_as_job:
        job = ExecutionService.create_job(
            db,
            org_id=organization_id,
            project_id=project_id,
            job_type="agent_task",
            user_id=auth.user_id,
            payload={"session_id": session.id, "agent_slug": agent_cfg.slug},
        )

    if user_message is not None:
        db.add(
            AgentMessage(
                session_id=session.id,
                role="user",
                content=user_message,
                message_parts_json=[{"kind": "user_prompt", "content": user_message}],
                job_id=job.id if job else None,
                token_count=estimate_tokens_marked(user_message),
                usage_source="estimated",
            )
        )
        db.flush()

    trace = TraceRecorder(
        name=f"agent.{agent_cfg.slug}",
        user_id=auth.user_id,
        project_id=project_id,
        session_id=session.id,
        agent_id=agent_cfg.id,
        job_id=job.id if job else None,
    )
    deps = AgentRunDeps(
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
    )

    candidates: list[ModelConfig | None] = list(model_chain) if model_chain else [None]
    last_exc: Exception | None = None
    active_model_cfg: ModelConfig | None = None
    result = None

    with _TRACER.start_as_current_span(f"agent.run.{agent_cfg.slug}") as span:
        span.set_attribute("agent.session_id", session.id)
        span.set_attribute("agent.project_id", project_id)
        for m_cfg in candidates:
            try:
                model = build_pydantic_ai_model(db, m_cfg)
                settings_obj = (
                    ModelSettings(
                        temperature=m_cfg.temperature,
                        top_p=m_cfg.top_p,
                        max_tokens=m_cfg.max_output_tokens,
                        timeout=float(m_cfg.timeout_seconds),
                    )
                    if m_cfg and m_cfg.provider != "test_double"
                    else None
                )
                result = await pydantic_agent.run(
                    user_message,
                    deps=deps,
                    model=model,
                    message_history=history_messages or None,
                    deferred_tool_results=deferred_tool_results,
                    model_settings=settings_obj,
                    usage_limits=UsageLimits(request_limit=agent_cfg.max_model_calls),
                )
                active_model_cfg = m_cfg
                break
            except AppError:
                raise
            except Exception as exc:  # noqa: BLE001
                cls = classify_model_error(exc)
                last_exc = exc
                trace.log_event("model_fallback", {"category": cls.category, "model": m_cfg.name if m_cfg else "test_double"})
                if not cls.fallback_eligible:
                    break

    if result is None:
        if job:
            ExecutionService.finish_job(db, job, status="failed", error_message=str(last_exc))
            db.commit()
        cls = classify_model_error(last_exc or RuntimeError("未知模型调用错误"))
        raise AppError(502, f"MODEL_{cls.category.upper()}", f"模型执行失败（{cls.category}）：{cls.message}")

    structured_data: dict[str, Any] | None = None
    if isinstance(result.output, DeferredToolRequests):
        _persist_deferred_approvals(deps, result.output)
        reply_text = f"检测到 {len(deps.pending_approvals)} 项有副作用工具操作，已暂停执行并等待人工审批确认。"
    elif isinstance(result.output, BaseModel):
        structured_data = result.output.model_dump(mode="json")
        reply_text = json.dumps(structured_data, ensure_ascii=False, indent=2)
    else:
        reply_text = str(result.output)

    in_tok, out_tok, usage_source = _extract_usage(result.usage, user_message or "", reply_text)
    if job:
        ExecutionService.finish_job(db, job, status="succeeded")

    assistant_msg = _finalize_turn_persistence(
        db,
        session=session,
        model_cfg=active_model_cfg,
        deps=deps,
        all_messages=list(result.all_messages()),
        new_messages=list(result.new_messages()),
        reply_text=reply_text,
        structured_data=structured_data,
        in_tokens=in_tok,
        out_tokens=out_tok,
        usage_source=usage_source,
        context_summary=updated_summary,
        budget_plan=budget_plan,
        job_id=job.id if job else None,
    )
    return {
        "message_id": assistant_msg.id,
        "session_id": session.id,
        "session_status": session.status,
        "trace_id": trace.trace_id,
        "job_id": job.id if job else None,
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
    pydantic_agent, history_messages, updated_summary, budget_plan = _build_runtime_context(
        db,
        auth=auth,
        organization_id=organization_id,
        project_id=project_id,
        user_project_role=user_project_role,
        session=session,
        agent_cfg=agent_cfg,
        model_chain=model_chain,
        load_skill_slugs=load_skill_slugs,
        require_streaming=True,
        structured_output_schema=structured_output_schema,
    )

    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            content=user_message,
            message_parts_json=[{"kind": "user_prompt", "content": user_message}],
            token_count=estimate_tokens_marked(user_message),
            usage_source="estimated",
        )
    )
    db.flush()

    trace = TraceRecorder(
        name=f"agent.stream.{agent_cfg.slug}",
        user_id=auth.user_id,
        project_id=project_id,
        session_id=session.id,
        agent_id=agent_cfg.id,
    )
    deps = AgentRunDeps(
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
    )

    yield f"event: meta\ndata: {json.dumps({'session_id': session.id, 'trace_id': trace.trace_id, 'loaded_skills': session.loaded_skills, 'context_window': budget_plan.context_window}, ensure_ascii=False)}\n\n"

    primary_cfg = model_chain[0] if model_chain else None
    model = build_pydantic_ai_model(db, primary_cfg)
    settings_obj = (
        ModelSettings(
            temperature=primary_cfg.temperature,
            top_p=primary_cfg.top_p,
            max_tokens=primary_cfg.max_output_tokens,
            timeout=float(primary_cfg.timeout_seconds),
        )
        if primary_cfg and primary_cfg.provider != "test_double"
        else None
    )

    streamed_chunks: list[str] = []
    try:
        async with pydantic_agent.iter(
            user_message,
            deps=deps,
            model=model,
            message_history=history_messages or None,
            model_settings=settings_obj,
            usage_limits=UsageLimits(request_limit=agent_cfg.max_model_calls),
        ) as agent_run:
            async for node in agent_run:
                if session.id in _CANCELLED_SESSIONS:
                    yield f"event: error\ndata: {json.dumps({'code': 'SESSION_CANCELLED', 'message': '用户已取消当前流式生成'}, ensure_ascii=False)}\n\n"
                    return
                if Agent.is_model_request_node(node):
                    async with node.stream(agent_run.ctx) as req_stream:
                        async for ev in req_stream:
                            if session.id in _CANCELLED_SESSIONS:
                                yield f"event: error\ndata: {json.dumps({'code': 'SESSION_CANCELLED', 'message': '用户已取消当前流式生成'}, ensure_ascii=False)}\n\n"
                                return
                            if isinstance(ev, PartStartEvent) and isinstance(ev.part, TextPart) and ev.part.content:
                                streamed_chunks.append(ev.part.content)
                                yield f"event: delta\ndata: {json.dumps({'text': ev.part.content}, ensure_ascii=False)}\n\n"
                            elif isinstance(ev, PartDeltaEvent) and isinstance(ev.delta, TextPartDelta) and ev.delta.content_delta:
                                streamed_chunks.append(ev.delta.content_delta)
                                yield f"event: delta\ndata: {json.dumps({'text': ev.delta.content_delta}, ensure_ascii=False)}\n\n"
                elif Agent.is_call_tools_node(node):
                    async with node.stream(agent_run.ctx) as tool_stream:
                        async for ev in tool_stream:
                            if isinstance(ev, FunctionToolCallEvent):
                                yield f"event: tool_call\ndata: {json.dumps({'tool': ev.part.tool_name, 'tool_call_id': ev.part.tool_call_id, 'args': ev.part.args_as_dict(), 'status': 'started'}, ensure_ascii=False)}\n\n"
                            elif isinstance(ev, FunctionToolResultEvent):
                                res_part = ev.part
                                yield f"event: tool_result\ndata: {json.dumps({'tool': getattr(res_part, 'tool_name', ''), 'tool_call_id': getattr(res_part, 'tool_call_id', ''), 'status': 'completed'}, ensure_ascii=False)}\n\n"

            final_res = agent_run.result
    except Exception as exc:  # noqa: BLE001
        cls = classify_model_error(exc)
        yield f"event: error\ndata: {json.dumps({'code': f'MODEL_{cls.category.upper()}', 'message': cls.message}, ensure_ascii=False)}\n\n"
        return

    assert final_res is not None
    structured_data: dict[str, Any] | None = None
    if isinstance(final_res.output, DeferredToolRequests):
        approvals = _persist_deferred_approvals(deps, final_res.output)
        for ap in approvals:
            yield f"event: approval_required\ndata: {json.dumps(ap, ensure_ascii=False)}\n\n"
        reply_text = f"检测到 {len(approvals)} 项有副作用工具操作，已暂停执行并等待人工审批确认。"
        if not streamed_chunks:
            yield f"event: delta\ndata: {json.dumps({'text': reply_text}, ensure_ascii=False)}\n\n"
    elif isinstance(final_res.output, BaseModel):
        structured_data = final_res.output.model_dump(mode="json")
        reply_text = json.dumps(structured_data, ensure_ascii=False, indent=2)
        if not streamed_chunks:
            yield f"event: delta\ndata: {json.dumps({'text': reply_text}, ensure_ascii=False)}\n\n"
    else:
        reply_text = "".join(streamed_chunks) or str(final_res.output)

    in_tok, out_tok, usage_source = _extract_usage(final_res.usage, user_message, reply_text)
    _finalize_turn_persistence(
        db,
        session=session,
        model_cfg=primary_cfg,
        deps=deps,
        all_messages=list(final_res.all_messages()),
        new_messages=list(final_res.new_messages()),
        reply_text=reply_text,
        structured_data=structured_data,
        in_tokens=in_tok,
        out_tokens=out_tok,
        usage_source=usage_source,
        context_summary=updated_summary,
        budget_plan=budget_plan,
    )
    yield f"event: usage\ndata: {json.dumps({'input_tokens': in_tok, 'output_tokens': out_tok, 'total_tokens': in_tok + out_tok, 'source': usage_source}, ensure_ascii=False)}\n\n"
    yield "event: done\ndata: [DONE]\n\n"
