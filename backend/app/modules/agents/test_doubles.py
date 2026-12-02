"""受控测试替身模型（仅在 provider='test_double' 测试模式下使用）。

支持原生 Pydantic AI 同步调用与真实异步分块流式输出（stream_function），用于确定性验证
工具调用、审批拦截、结构化输出与 SSE 增量推送契约。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel


def _extract_latest_user_text(messages: list[ModelMessage]) -> str:
    for msg in reversed(messages):
        for part in msg.parts:
            if getattr(part, "part_kind", "") == "user-prompt":
                return str(part.content)
    return ""


def _extract_recent_tool_returns(messages: list[ModelMessage]) -> list[str]:
    last_msg = messages[-1] if messages else None
    if last_msg is None:
        return []
    if any(getattr(p, "part_kind", "") == "user-prompt" for p in last_msg.parts):
        return []
    returns = [
        f"{getattr(p, 'tool_name', 'tool')}: {str(p.content)[:360]}"
        for p in last_msg.parts
        if getattr(p, "part_kind", "") == "tool-return" and getattr(p, "tool_name", "") != "final_result"
    ]
    return returns


def _structured_action_from_info(info: AgentInfo, user_text: str) -> tuple[str, Any]:
    out_tool = info.output_tools[0]
    schema_title = str((out_tool.parameters_json_schema or {}).get("title") or out_tool.name)
    return "structured", (out_tool.name, schema_title, user_text)


_ToolRule = tuple[
    Callable[[str, str], bool],
    str,
    Callable[[str], dict[str, Any]],
    str,
]

_KEYWORD_TOOL_RULES: tuple[_ToolRule, ...] = (
    (
        lambda text, low: ("本地流水线" in text or "local_pipeline" in low) and "publish" in low,
        "publish_local_pipeline",
        lambda _t: {"pipeline_id": 1},
        "tc_local_pub_1",
    ),
    (
        lambda text, low: "工作区" in text or "workspace" in low,
        "inspect_workspace",
        lambda _t: {"workspace_path": "."},
        "tc_ws_1",
    ),
    (
        lambda text, low: "构建配置" in text or "analyze_project_build" in low,
        "analyze_project_build",
        lambda _t: {"workspace_path": "."},
        "tc_build_1",
    ),
    (
        lambda text, low: "套件" in text or "execute_test_suite" in low,
        "execute_test_suite",
        lambda _t: {"suite_id": 1},
        "tc_suite_1",
    ),
    (
        lambda text, low: "缺陷" in text or "create_defect" in low,
        "create_defect_draft",
        lambda _t: {"title": "Agent 发现的接口异常", "severity": "high"},
        "tc_bug_1",
    ),
    (
        lambda text, low: "用例草稿" in text or "create_test_case_draft" in low,
        "create_test_case_draft",
        lambda _t: {"title": "退款接口幂等性校验用例", "case_type": "api", "priority": "P0"},
        "tc_case_1",
    ),
    (
        lambda text, low: "知识" in text or "rag" in low,
        "search_knowledge",
        lambda text: {"query": text[:60], "top_k": 3},
        "tc_rag_1",
    ),
    (
        lambda text, low: "接口" in text or "api" in low,
        "query_apis",
        lambda _t: {"limit": 10},
        "tc_api_1",
    ),
)


def _decide_test_double_action(messages: list[ModelMessage], info: AgentInfo) -> tuple[str, Any]:
    """根据原生 Pydantic AI 消息历史决定受控 test_double 的确定性响应。"""
    user_text = _extract_latest_user_text(messages)
    tool_summaries = _extract_recent_tool_returns(messages)
    if tool_summaries:
        if info.output_tools:
            return _structured_action_from_info(info, user_text)
        reply = "[test_double] 已完成原生工具调用与安全策略检查，结果摘要：\n" + "\n".join(
            f"- {s}" for s in tool_summaries
        )
        return "text", reply

    if info.output_tools and "查询" not in user_text and "检索" not in user_text:
        return _structured_action_from_info(info, user_text)

    available_names = {t.name for t in (info.function_tools or [])}
    lower = user_text.lower()
    for matcher, tool_name, args_builder, call_id in _KEYWORD_TOOL_RULES:
        if tool_name in available_names and matcher(user_text, lower):
            return "tool", (tool_name, args_builder(user_text), call_id)

    if info.output_tools and not available_names:
        return _structured_action_from_info(info, user_text)
    if "query_project" in available_names:
        return "tool", ("query_project", {}, "tc_proj_1")
    return "text", f"[test_double] 已收到消息：{user_text[:120]}"


def _build_structured_test_double_args(tool_name: str, user_text: str) -> dict[str, Any]:
    if tool_name == "SupervisorOutput":
        return {"reply": "[test_double] 当前会话模型响应", "intent": "answer"}
    if tool_name == "ReviewerModelOutput":
        return {"decision": "passed", "summary": "[test_double] 结构化复审夹具"}
    if tool_name == "StructuredTaskPlan":
        task = json.loads(user_text)
        return {
            "goal": task["goal"], "budget": task["budget"],
            "nodes": [{"node_key": "research", "title": "检索项目知识", "role_template": "rag_researcher",
                       "inputs": {"skip_artifact": True}, "token_budget": min(16000, task["budget"]["token_budget"]),
                       "timeout_seconds": min(300, task["timeout_seconds"])}],
        }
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
        chunk_size = 16
        for i in range(0, len(text), chunk_size):
            yield text[i : i + chunk_size]
            await asyncio.sleep(0)

    return FunctionModel(_sync_fn, stream_function=_stream_fn)
