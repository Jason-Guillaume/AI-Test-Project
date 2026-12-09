"""基于 Pydantic AI 2.77.0 原生 `run_stream_events` 的角色流式执行器。

核心职责：
- 使用 `agent.run_stream_events` 提取真实的增量文本块（`TextPartDelta` 与结构化输出工具增量 JSON 的 `reply` 字段），绝不模拟打字机；
- 严格脱敏与隔离（E2）：彻底丢弃 `ThinkingPart` / `ThinkingPartDelta`，绝不暴露原始推理文本或半截结构化 JSON；
- 模型不支持流式（`supports_streaming=False` 或 `stream_function is None`）时显式发射 `session.non_streaming` 状态事件；
- 在未由 `toolset_builder` 包装去重的情况下转发实时 `FunctionToolCallEvent` / `FunctionToolResultEvent`，避免重复事件；
- 支持按取消信号在流式与非流式调用中及时中止。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pydantic_core
from pydantic_ai import Agent
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
)

from app.core.errors import AppError
from app.core.redaction import redact_sensitive_text
from app.modules.agents.event_envelope import redact_and_bound_payload
from app.modules.agents.models import ModelConfig


@dataclass
class RoleStream:
    """角色执行流式回调与统一事件下沉通道（兼容旧版 `(on_reply, cancelled)` 位置参数）。"""

    on_reply: Callable[[str], None]
    cancelled: Callable[[], bool]
    first_token_ms: int | None = None
    on_event: Callable[[str, dict[str, Any]], None] | None = None
    on_delta: Callable[[dict[str, Any]], None] | None = None
    turn_id: int | None = None
    attempt_prefix: str = ""
    emit_text_deltas: bool = True
    emitted_tool_call_ids: set[str] = field(default_factory=set)
    emitted_terminal_tool_call_ids: set[str] = field(default_factory=set)

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        """向事件下沉通道发送统一事件（屏蔽推理文本事件），并记录外部已发射的工具调用 ID 以防重复转发。"""
        if event_type == "model.thinking.delta":
            return
        if event_type in {"tool.started", "tool.completed", "tool.failed", "tool.timeout"}:
            call_id = payload.get("call_id")
            if isinstance(call_id, str) and call_id:
                self.emitted_tool_call_ids.add(call_id)
                if event_type != "tool.started":
                    self.emitted_terminal_tool_call_ids.add(call_id)
        if self.on_event is not None:
            self.on_event(event_type, payload)


@dataclass
class _AttemptStreamState:
    """单次模型尝试的增量解码与工具计时状态。"""

    attempt_id: str
    started: float
    content_seq: int = 0
    emitted_reply: str = ""
    output_tool_indices: set[int] = field(default_factory=set)
    output_tool_buffers: dict[int, str] = field(default_factory=dict)
    json_text_indices: set[int] = field(default_factory=set)
    text_buffers: dict[int, str] = field(default_factory=dict)
    tool_started_at: dict[str, float] = field(default_factory=dict)
    forwarded_tool_calls: set[str] = field(default_factory=set)


def resolve_streaming_supported(cfg: ModelConfig | None, model_obj: Any) -> bool:
    """判定当前候选模型与底层适配器是否真正支持增量流式输出。"""
    if cfg is not None and not getattr(cfg, "supports_streaming", True):
        return False
    return getattr(model_obj, "stream_function", True) is not None


def _collect_function_tool_names(agent: Agent) -> set[str]:
    """提取 Agent 上注册的普通函数工具名集合，用于区分结构化输出工具。"""
    names: set[str] = set()
    fn_toolset = getattr(agent, "_function_toolset", None)
    if fn_toolset is not None and isinstance(getattr(fn_toolset, "tools", None), dict):
        names.update(fn_toolset.tools.keys())
    for toolset in getattr(agent, "_user_toolsets", None) or ():
        tools_map = getattr(toolset, "tools", None)
        if isinstance(tools_map, dict):
            names.update(tools_map.keys())
    return names


def _looks_like_structured_json_prefix(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("{") or stripped.startswith("[") or stripped.startswith("```")


def _extract_partial_reply(raw_json: str) -> str | None:
    """使用 pydantic_core 部分 JSON 解析提取结构化输出工具中的实时 `reply` 字符串。"""
    cleaned = raw_json.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:]) if len(lines) > 1 else ""
    if not cleaned or '"reply"' not in cleaned:
        return None
    try:
        parsed = pydantic_core.from_json(cleaned, allow_partial="trailing-strings")
    except ValueError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("reply"), str):
        return parsed["reply"]
    return None


def _publish_delta(
    stream: RoleStream,
    state: _AttemptStreamState,
    *,
    delivery_mode: str,
    delta_text: str,
    cumulative_text: str,
    part_index: int,
) -> None:
    """将脱敏后的真实增量块或累积修正块推送到流式回调，并记录首字延迟。"""
    if stream.first_token_ms is None:
        stream.first_token_ms = round((time.monotonic() - state.started) * 1000)
    payload: dict[str, Any] = {
        "delivery_mode": delivery_mode,
        "delta_text": delta_text,
        "part_index": part_index,
        "content_seq": state.content_seq,
        "attempt_id": state.attempt_id,
    }
    if delivery_mode == "cumulative":
        payload["cumulative_text"] = cumulative_text
    state.content_seq += 1
    state.emitted_reply = cumulative_text
    if stream.on_delta is not None:
        stream.on_delta(payload)
    else:
        stream.on_reply(cumulative_text)


def _emit_incremental_reply(
    stream: RoleStream,
    state: _AttemptStreamState,
    raw_reply: str,
    part_index: int,
) -> None:
    """将结构化输出的当前 `reply` 转换为严格增量 delta（前缀回退时降级为 cumulative）。"""
    safe_reply = redact_sensitive_text(raw_reply)
    if not safe_reply or safe_reply == state.emitted_reply:
        return
    if safe_reply.startswith(state.emitted_reply):
        delta = safe_reply[len(state.emitted_reply) :]
        if delta:
            _publish_delta(stream, state, delivery_mode="delta", delta_text=delta, cumulative_text=safe_reply, part_index=part_index)
    else:
        _publish_delta(stream, state, delivery_mode="cumulative", delta_text="", cumulative_text=safe_reply, part_index=part_index)


def _has_live_toolset(agent: Agent) -> bool:
    """判定 Agent 是否挂载了自行实时上报工具事件的工具集。"""
    return any(
        getattr(toolset, "_emits_live_tool_events", False) is True
        for toolset in (getattr(agent, "_user_toolsets", None) or ())
    )


def _should_skip_tool_forward(deps: Any, stream: RoleStream, call_id: str, *, live_toolset: bool = False) -> bool:
    """当工具包装器已通过 `on_event` 实时上报该工具事件时跳过重复转发。"""
    if live_toolset:
        return True
    if call_id and call_id in stream.emitted_tool_call_ids:
        return True
    if deps is not None and getattr(deps, "on_event", None) is not None:
        return True
    emitted = getattr(deps, "emitted_tool_call_ids", None) if deps is not None else None
    return bool(call_id and isinstance(emitted, (set, frozenset)) and call_id in emitted)


def _emit_text_or_json_chunk(
    stream: RoleStream, state: _AttemptStreamState, *, index: int, text: str, allow_detect_json: bool
) -> None:
    if not stream.emit_text_deltas or not text:
        return
    if index in state.json_text_indices or (allow_detect_json and _looks_like_structured_json_prefix(text)):
        state.json_text_indices.add(index)
        buf = state.text_buffers.get(index, "") + text
        state.text_buffers[index] = buf
        partial = _extract_partial_reply(buf)
        if partial:
            _emit_incremental_reply(stream, state, partial, index)
        return
    chunk = redact_sensitive_text(text)
    _publish_delta(
        stream, state, delivery_mode="delta", delta_text=chunk,
        cumulative_text=state.emitted_reply + chunk, part_index=index,
    )


def _handle_part_start(
    ev: PartStartEvent, stream: RoleStream, state: _AttemptStreamState, function_tool_names: set[str]
) -> None:
    part = ev.part
    if isinstance(part, ThinkingPart):
        return  # E2 安全约束：彻底丢弃原始推理文本
    if isinstance(part, TextPart) and part.content:
        _emit_text_or_json_chunk(stream, state, index=ev.index, text=part.content, allow_detect_json=True)
    elif isinstance(part, ToolCallPart) and part.tool_name not in function_tool_names:
        state.output_tool_indices.add(ev.index)
        if not stream.emit_text_deltas:
            return
        if isinstance(part.args, dict) and isinstance(part.args.get("reply"), str):
            _emit_incremental_reply(stream, state, part.args["reply"], ev.index)
        elif isinstance(part.args, str):
            state.output_tool_buffers[ev.index] = part.args
            partial = _extract_partial_reply(part.args)
            if partial:
                _emit_incremental_reply(stream, state, partial, ev.index)


def _handle_part_delta(ev: PartDeltaEvent, stream: RoleStream, state: _AttemptStreamState) -> None:
    delta = ev.delta
    if isinstance(delta, ThinkingPartDelta):
        return  # E2 安全约束：彻底丢弃原始推理增量
    if isinstance(delta, TextPartDelta) and delta.content_delta:
        can_detect = not state.emitted_reply and ev.index not in state.text_buffers
        _emit_text_or_json_chunk(stream, state, index=ev.index, text=delta.content_delta, allow_detect_json=can_detect)
    elif isinstance(delta, ToolCallPartDelta) and ev.index in state.output_tool_indices and delta.args_delta:
        if not stream.emit_text_deltas:
            return
        buf = state.output_tool_buffers.get(ev.index, "") + delta.args_delta
        state.output_tool_buffers[ev.index] = buf
        partial = _extract_partial_reply(buf)
        if partial:
            _emit_incremental_reply(stream, state, partial, ev.index)


def _handle_tool_event(
    ev: FunctionToolCallEvent | FunctionToolResultEvent,
    stream: RoleStream,
    state: _AttemptStreamState,
    deps: Any,
    *,
    live_toolset: bool = False,
) -> None:
    part = ev.part
    call_id = str(getattr(part, "tool_call_id", "") or "")
    tool_name = str(getattr(part, "tool_name", "") or "")
    tool_source = "mcp" if tool_name.startswith("mcp_") else "platform"
    if isinstance(ev, FunctionToolCallEvent):
        if _should_skip_tool_forward(deps, stream, call_id, live_toolset=live_toolset):
            return
        state.tool_started_at[call_id] = time.monotonic()
        state.forwarded_tool_calls.add(call_id)
        raw_args = part.args_as_dict() if hasattr(part, "args_as_dict") else {}
        stream.emit(
            "tool.started",
            redact_and_bound_payload(
                {"call_id": call_id, "tool_name": tool_name, "tool_source": tool_source, "args_summary": raw_args, "attempt_id": state.attempt_id},
                bound_tool_summaries=True,
            ),
        )
        return

    if call_id not in state.forwarded_tool_calls or (call_id and call_id in stream.emitted_terminal_tool_call_ids):
        return
    started_at = state.tool_started_at.pop(call_id, time.monotonic())
    duration_ms = max(0, round((time.monotonic() - started_at) * 1000))
    outcome = str(getattr(part, "outcome", "success") or "success")
    content = getattr(part, "content", "")
    is_failed = outcome in {"failed", "retried"}
    event_type = "tool.failed" if is_failed else "tool.completed"
    body: dict[str, Any] = {
        "call_id": call_id,
        "tool_name": tool_name,
        "tool_source": tool_source,
        "status": "failed" if is_failed else "succeeded",
        "duration_ms": duration_ms,
        "attempt_id": state.attempt_id,
    }
    if is_failed:
        body["error_code"] = "TOOL_EXECUTION_FAILED"
        body["error_message"] = redact_sensitive_text(str(content))[:500]
    else:
        body["result_summary"] = {"preview": redact_sensitive_text(str(content))[:1000]}
    stream.emit(event_type, redact_and_bound_payload(body, bound_tool_summaries=True))


async def _await_cancellable(coro: Any, cancelled: Callable[[], bool]) -> Any:
    """在异步协程运行期间每 100ms 检查一次取消标志，确保停止回复可及时生效。"""
    running = asyncio.create_task(coro)
    try:
        while not running.done():
            if cancelled():
                raise AppError(409, "SESSION_CANCELLED", "已取消本次 Supervisor 对话")
            await asyncio.wait({running}, timeout=0.1)
        return running.result()
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


async def read_role_model_stream(
    agent: Agent,
    prompt: str | None,
    options: dict[str, Any],
    *,
    stream: RoleStream | None,
    cfg: ModelConfig | None,
    role: str,
    attempt_id: str,
    attempt_no: int,
    started: float,
) -> tuple[Any, Any, list[Any]]:
    """执行单次角色模型调用：流式模型走原生 `run_stream_events`，非流式模型显式发射降级状态。"""
    model_obj = options.get("model")
    streaming_supported = resolve_streaming_supported(cfg, model_obj)
    model_id = cfg.model_id if cfg is not None else "test_double"
    provider = cfg.provider if cfg is not None else "test_double"

    if stream is not None:
        stream.emit(
            "model.attempt.started",
            {
                "role": role, "model_config_id": cfg.id if cfg else None, "model_id": model_id,
                "provider": provider, "streaming_supported": streaming_supported,
                "attempt_id": attempt_id, "attempt_no": attempt_no,
            },
        )

    if stream is None or not streaming_supported:
        if stream is not None:
            stream.emit(
                "session.non_streaming",
                {"reason": "model_capability_disabled", "role": role, "model_id": model_id, "provider": provider, "attempt_id": attempt_id},
            )
            result = await _await_cancellable(agent.run(prompt, **options), stream.cancelled)
            if stream.first_token_ms is None:
                stream.first_token_ms = round((time.monotonic() - started) * 1000)
            if stream.emit_text_deltas and stream.on_delta is None:
                reply = redact_sensitive_text(getattr(result.output, "reply", ""))
                if reply:
                    stream.on_reply(reply)
            return result.output, result.usage, list(result.all_messages())
        result = await agent.run(prompt, **options)
        return result.output, result.usage, list(result.all_messages())

    fn_tool_names = _collect_function_tool_names(agent)
    live_toolset = _has_live_toolset(agent)
    deps = options.get("deps")
    state = _AttemptStreamState(attempt_id=attempt_id, started=started)

    async def consume() -> tuple[Any, Any, list[Any]]:
        async with agent.run_stream_events(prompt, **options) as events:
            async for ev in events:
                if stream.cancelled():
                    raise AppError(409, "SESSION_CANCELLED", "已取消本次 Supervisor 对话")
                if isinstance(ev, PartStartEvent):
                    _handle_part_start(ev, stream, state, fn_tool_names)
                elif isinstance(ev, PartDeltaEvent):
                    _handle_part_delta(ev, stream, state)
                elif isinstance(ev, (FunctionToolCallEvent, FunctionToolResultEvent)):
                    _handle_tool_event(ev, stream, state, deps, live_toolset=live_toolset)
            final_res = events.result
            assert final_res is not None
            return final_res.output, final_res.usage, list(final_res.all_messages())

    return await _await_cancellable(consume(), stream.cancelled)
