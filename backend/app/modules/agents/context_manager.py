"""上下文管理与原生 Pydantic AI 消息历史持久化。

职责边界：
- 使用 Pydantic AI 官方 `ModelMessagesTypeAdapter` 无损序列化/反序列化原生消息结构
  （保留 UserPromptPart、TextPart、ToolCallPart、ToolReturnPart、RetryPromptPart）；
- 按模型上下文窗口分配明确预算：系统提示词、工具描述、知识检索、历史消息与输出预留；
- 长会话自动压缩旧轮次为结构化摘要（context_summary）并保留关键任务状态（task_state_json），
  严禁简单固定截断为最近 6 条或每条 300 字符；
- 严格区分供应商真实 Usage（usage_source="provider"）与估算值（usage_source="estimated"）。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from app.modules.agents.models import AgentConfig, AgentMessage, AgentSession, ModelConfig


@dataclass(frozen=True)
class ContextBudgetPlan:
    """单轮对话的上下文窗口预算分配方案。"""

    context_window: int
    output_reserve_tokens: int
    system_prompt_budget: int
    tool_schema_budget: int
    knowledge_budget: int
    history_budget: int
    estimated_system_tokens: int
    estimated_tool_tokens: int
    estimated_history_tokens: int
    compacted_turns: int


def estimate_tokens_marked(text: str) -> int:
    """仅用于前置预算估算与无 Usage 返回时的兜底，调用方必须标记 usage_source='estimated'。"""
    if not text:
        return 0
    # 中文字符约 1.5 字/token，ASCII 约 4 字符/token，保守向上取整避免上下文溢出
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(math.ceil(ascii_chars / 3.8 + non_ascii * 0.75), 1)


def estimate_model_message_tokens(msg: ModelMessage) -> int:
    """估算单条原生 Pydantic AI ModelMessage 的 Token 占用（含工具调用参数与返回体）。"""
    total = 8  # role / framing overhead
    for part in msg.parts:
        kind = getattr(part, "part_kind", "")
        if kind in {"user-prompt", "text", "system-prompt"}:
            total += estimate_tokens_marked(str(getattr(part, "content", "")))
        elif kind == "tool-call":
            args = getattr(part, "args", "")
            args_str = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
            total += estimate_tokens_marked(str(getattr(part, "tool_name", "")) + args_str) + 12
        elif kind == "tool-return":
            content = getattr(part, "content", "")
            content_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            total += estimate_tokens_marked(content_str) + 12
        else:
            total += estimate_tokens_marked(str(getattr(part, "content", "")))
    return total


def dump_native_messages(messages: list[ModelMessage]) -> list[dict[str, Any]]:
    """使用 Pydantic AI 原生 ModelMessagesTypeAdapter 序列化消息历史为 JSONB 列表。"""
    if not messages:
        return []
    return list(ModelMessagesTypeAdapter.dump_python(messages, mode="json"))


def load_native_messages(raw: list[dict[str, Any]] | None) -> list[ModelMessage]:
    """使用 Pydantic AI 原生 ModelMessagesTypeAdapter 从 JSONB 恢复原生 ModelMessage 列表。"""
    if not raw:
        return []
    try:
        return list(ModelMessagesTypeAdapter.validate_python(raw))
    except Exception:  # noqa: BLE001
        return []


def extract_message_parts_summary(messages: list[ModelMessage]) -> list[dict[str, Any]]:
    """将本轮新增的原生 Pydantic AI 消息结构提取为可读的结构化 parts 列表落库展示。"""
    parts_out: list[dict[str, Any]] = []
    for msg in messages:
        msg_kind = getattr(msg, "kind", "")
        for part in msg.parts:
            p_kind = getattr(part, "part_kind", "")
            if p_kind == "user-prompt":
                parts_out.append({"kind": "user_prompt", "content": str(part.content)})
            elif p_kind == "text":
                parts_out.append({"kind": "text", "content": str(part.content)})
            elif p_kind == "tool-call":
                parts_out.append(
                    {
                        "kind": "tool_call",
                        "tool_call_id": getattr(part, "tool_call_id", ""),
                        "tool_name": getattr(part, "tool_name", ""),
                        "args": part.args_as_dict() if hasattr(part, "args_as_dict") else getattr(part, "args", {}),
                    }
                )
            elif p_kind == "tool-return":
                parts_out.append(
                    {
                        "kind": "tool_return",
                        "tool_call_id": getattr(part, "tool_call_id", ""),
                        "tool_name": getattr(part, "tool_name", ""),
                        "content": part.content if isinstance(part.content, (str, dict, list)) else str(part.content),
                    }
                )
            elif p_kind == "retry-prompt":
                parts_out.append({"kind": "retry_prompt", "content": str(getattr(part, "content", ""))})
            elif msg_kind:
                parts_out.append({"kind": p_kind or msg_kind, "content": str(getattr(part, "content", ""))[:500]})
    return parts_out


def _summarize_dropped_messages(dropped: list[ModelMessage], existing_summary: str) -> str:
    """将超出历史预算的早期消息压缩为紧凑的结构化摘要，保留关键意图、工具结论与未决事项。"""
    lines: list[str] = []
    if existing_summary:
        lines.append(existing_summary.strip())
    for msg in dropped:
        for part in msg.parts:
            if isinstance(part, UserPromptPart):
                text = str(part.content).strip().replace("\n", " ")
                if text:
                    lines.append(f"- 用户诉求：{text[:180]}")
            elif isinstance(part, ToolCallPart):
                lines.append(f"- 调用工具：{part.tool_name}")
            elif isinstance(part, ToolReturnPart):
                body = str(part.content).strip().replace("\n", " ")
                lines.append(f"- 工具结果({part.tool_name})：{body[:160]}")
            elif isinstance(part, TextPart):
                text = str(part.content).strip().replace("\n", " ")
                if text:
                    lines.append(f"- 助手结论：{text[:180]}")
    # 保持摘要在合理上限内（保留最新压缩段）
    merged = "\n".join(lines[-24:])
    return merged[:3000]


def _group_atomic_turns(messages: list[ModelMessage]) -> list[list[ModelMessage]]:
    """将原生消息按完整对话轮次分组，确保 tool_call 与对应 tool_return 不被拆分破坏协议合法性。"""
    groups: list[list[ModelMessage]] = []
    current: list[ModelMessage] = []
    for msg in messages:
        has_user_prompt = isinstance(msg, ModelRequest) and any(
            getattr(p, "part_kind", "") == "user-prompt" for p in msg.parts
        )
        if has_user_prompt and current:
            groups.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        groups.append(current)
    return groups


def prepare_context_window(
    session: AgentSession,
    agent_cfg: AgentConfig,
    model_cfg: ModelConfig | None,
    *,
    system_prompt: str,
    tool_schemas_text: str,
    knowledge_budget_ratio: float = 0.15,
) -> tuple[list[ModelMessage], str, ContextBudgetPlan]:
    """根据模型上下文窗口与 Agent 预算准备原生 message_history，必要时执行长会话压缩。"""
    model_window = model_cfg.context_window if model_cfg else 32768
    effective_window = min(model_window, max(agent_cfg.token_budget, 2048))
    output_reserve = min(
        agent_cfg.output_reserve_tokens,
        model_cfg.max_output_tokens if model_cfg else agent_cfg.output_reserve_tokens,
        effective_window // 3,
    )
    available = max(effective_window - output_reserve, 512)

    system_budget = max(int(available * 0.20), 256)
    tool_budget = max(int(available * 0.20), 256)
    knowledge_budget = max(int(available * knowledge_budget_ratio), 256)

    est_system = estimate_tokens_marked(system_prompt)
    est_tools = estimate_tokens_marked(tool_schemas_text)
    history_budget = max(available - min(est_system, system_budget) - min(est_tools, tool_budget), 256)

    native_messages = load_native_messages(session.pydantic_messages_json)
    groups = _group_atomic_turns(native_messages)

    kept_groups: list[list[ModelMessage]] = []
    used_history_tokens = 0
    for grp in reversed(groups):
        grp_tokens = sum(estimate_model_message_tokens(m) for m in grp)
        if used_history_tokens + grp_tokens > history_budget and kept_groups:
            break
        kept_groups.append(grp)
        used_history_tokens += grp_tokens
    kept_groups.reverse()

    compacted_count = len(groups) - len(kept_groups)
    summary = session.context_summary or ""
    if compacted_count > 0:
        dropped_msgs = [m for grp in groups[:compacted_count] for m in grp]
        summary = _summarize_dropped_messages(dropped_msgs, summary)

    kept_messages = [m for grp in kept_groups for m in grp]
    plan = ContextBudgetPlan(
        context_window=effective_window,
        output_reserve_tokens=output_reserve,
        system_prompt_budget=system_budget,
        tool_schema_budget=tool_budget,
        knowledge_budget=knowledge_budget,
        history_budget=history_budget,
        estimated_system_tokens=est_system,
        estimated_tool_tokens=est_tools,
        estimated_history_tokens=used_history_tokens,
        compacted_turns=compacted_count,
    )
    return kept_messages, summary, plan


def trim_history_by_budget(messages: list[AgentMessage], token_budget: int) -> list[dict[str, Any]]:
    """按 token_budget 裁剪消息记录（保留完整内容与角色，不做 6 条或 300 字符硬截断）。"""
    budget = max(token_budget, 200)
    used = 0
    selected: list[dict[str, Any]] = []
    for m in reversed(messages):
        est = m.token_count if m.token_count > 0 else estimate_tokens_marked(m.content)
        if used + est > budget and selected:
            break
        selected.append({"role": m.role, "content": m.content, "parts": m.message_parts_json or []})
        used += est
    selected.reverse()
    return selected
