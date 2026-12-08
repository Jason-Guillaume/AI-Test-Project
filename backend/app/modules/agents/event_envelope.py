"""SuperAgent 统一实时事件信封（Schema v1.0）、事件家族归类、脱敏与 SSE 帧格式化模块。

核心职责：
- 统一会话流、任务事件流、Supervisor 对话流与持久事件查询的增量事件信封格式；
- 保留存量顶层兼容字段（`id`、`worker_run_id`、`attempt_no`、`plan_version`、`trace_id`、`job_id`、`job_event_id` 等）；
- 对所有 `payload` 执行递归敏感脱敏与大字段摘要体积裁剪（<= 2 KB），禁止泄露凭据或令牌；
- 提供轮次 SSE 信封发射器及上下文/RAG/完成态标准载荷构建器。
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.core.redaction import redact_sensitive_data, redact_sensitive_text

SCHEMA_VERSION = "1.0"
DEFAULT_SUMMARY_MAX_BYTES = 2048

_EXACT_FAMILY_MAP: dict[str, str] = {
    "delta": "model",
    "token": "model",
    "accepted": "model",
    "meta": "model",
    "tool_call": "tool",
    "tool_result": "tool",
    "task_created": "delegation",
    "approval_required": "human",
    "usage": "completion",
    "done": "completion",
    "completed": "completion",
    "task.completed": "completion",
    "task.failed": "completion",
    "task.cancelled": "completion",
    "error": "system",
}

_PREFIX_FAMILY_MAP: tuple[tuple[str, str], ...] = (
    ("context.", "context"),
    ("rag.", "context"),
    ("skill.", "context"),
    ("turn.", "model"),
    ("model.", "model"),
    ("session.", "model"),
    ("tool.", "tool"),
    ("task.", "delegation"),
    ("worker.", "delegation"),
    ("human.", "human"),
    ("approval.", "human"),
    ("artifact.", "artifact"),
    ("usage.", "completion"),
    ("stream.", "system"),
    ("cursor.", "system"),
)

# 仅在内存流式传输、绝不逐条落库 PostgreSQL 的临时事件类型
EPHEMERAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "session.message.delta",
        "model.thinking.delta",
        "stream.heartbeat",
        "session.non_streaming",
    }
)


def resolve_event_family(event_type: str) -> str:
    """将点分事件名映射为契约定义的八大粗粒度事件家族之一。"""
    normalized = (event_type or "").strip()
    if normalized in _EXACT_FAMILY_MAP:
        return _EXACT_FAMILY_MAP[normalized]
    for prefix, family in _PREFIX_FAMILY_MAP:
        if normalized.startswith(prefix):
            return family
    return "system"


def _bound_summary_value(value: Any, max_bytes: int) -> Any:
    """将工具参数或结果摘要控制在指定 UTF-8 字节上限以内，保留可解析结构。"""
    encoded = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    preview = encoded[: max(64, max_bytes - 96)].decode("utf-8", errors="ignore")
    return {"truncated": True, "original_bytes": len(encoded), "preview": preview}


def redact_and_bound_payload(
    payload: dict[str, Any] | None,
    *,
    bound_tool_summaries: bool = False,
    summary_max_bytes: int = DEFAULT_SUMMARY_MAX_BYTES,
) -> dict[str, Any]:
    """对事件载荷执行递归脱敏；可选裁剪工具参数/结果摘要至 <= 2 KB。"""
    safe = redact_sensitive_data(payload or {})
    if not isinstance(safe, dict):
        safe = {"value": safe}
    result = dict(safe)
    if bound_tool_summaries:
        for key in ("args_summary", "result_summary", "args", "result"):
            if key in result and result[key] is not None:
                result[key] = _bound_summary_value(result[key], summary_max_bytes)
    return result


def build_event_envelope(
    *,
    event_type: str,
    project_id: int,
    sequence: int,
    event_id: int | str | None = None,
    session_id: int | None = None,
    turn_id: int | None = None,
    task_id: int | None = None,
    worker_id: int | None = None,
    attempt_id: str | None = None,
    correlation_id: str = "",
    payload: dict[str, Any] | None = None,
    timestamp: str | None = None,
    attempt_no: int | None = None,
    plan_version: int | None = None,
    trace_id: str = "",
    job_id: int | None = None,
    job_event_id: int | None = None,
    bound_tool_summaries: bool = False,
    compat_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造 schema_version='1.0' 的统一增量事件信封，并保留旧版兼容别名字段。"""
    safe_payload = redact_and_bound_payload(
        payload,
        bound_tool_summaries=bound_tool_summaries or event_type.startswith("tool."),
    )
    resolved_ts = timestamp or datetime.now(UTC).isoformat()
    if event_id is not None:
        resolved_event_id: int | str = event_id
    else:
        scope = turn_id if turn_id is not None else (session_id if session_id is not None else (task_id or 0))
        resolved_event_id = f"eph_{scope}_{sequence}"

    numeric_id = event_id if isinstance(event_id, int) else sequence
    envelope: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "event_id": resolved_event_id,
        "sequence": int(sequence),
        "project_id": int(project_id),
        "session_id": session_id,
        "turn_id": turn_id,
        "task_id": task_id,
        "worker_id": worker_id,
        "attempt_id": attempt_id,
        "timestamp": resolved_ts,
        "event_family": resolve_event_family(event_type),
        "event_type": event_type,
        "correlation_id": redact_sensitive_text(correlation_id or ""),
        "payload": safe_payload,
        "id": numeric_id,
        "worker_run_id": worker_id,
        "attempt_no": attempt_no,
        "plan_version": plan_version,
        "trace_id": trace_id or "",
        "job_id": job_id,
        "job_event_id": job_event_id,
    }
    if compat_fields:
        safe_compat = redact_sensitive_data(compat_fields)
        if isinstance(safe_compat, dict):
            for key, value in safe_compat.items():
                if key not in envelope or (envelope[key] is None and value is not None):
                    envelope[key] = value
    return envelope


def format_sse_event(
    event_name: str,
    data: dict[str, Any] | str,
    *,
    event_id: int | str | None = None,
    event_first: bool = False,
) -> str:
    """将统一事件信封格式化为标准 SSE 帧（支持携带单调 `id:` 游标）。"""
    encoded = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    lines: list[str] = []
    if event_first:
        lines.append(f"event: {event_name}")
        if event_id is not None:
            lines.append(f"id: {event_id}")
    else:
        if event_id is not None:
            lines.append(f"id: {event_id}")
        lines.append(f"event: {event_name}")
    lines.append(f"data: {encoded}")
    return "\n".join(lines) + "\n\n"


class TurnSseEmitter:
    """单轮对话 SSE 统一信封构建器（单调序号、关联 ID 与兼容顶层字段）。"""

    def __init__(self, *, project_id: int, session_id: int, turn_id: int) -> None:
        self.project_id = project_id
        self.session_id = session_id
        self.turn_id = turn_id
        self.correlation_id = f"corr_{session_id}_{turn_id}"
        self.seq = 0

    def frame(
        self,
        event_name: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        compat_fields: dict[str, Any] | None = None,
        task_id: int | None = None,
        attempt_id: str | None = None,
    ) -> str:
        self.seq += 1
        envelope = build_event_envelope(
            event_type=event_type,
            project_id=self.project_id,
            session_id=self.session_id,
            turn_id=self.turn_id,
            task_id=task_id,
            sequence=self.seq,
            attempt_id=attempt_id,
            correlation_id=self.correlation_id,
            payload=payload,
            compat_fields=compat_fields,
        )
        return format_sse_event(event_name, envelope, event_id=self.seq)


def iter_replayed_turn_frames(
    emitter: TurnSseEmitter,
    *,
    client_msg_id: str,
    user_msg_id: int,
    replayed: dict[str, Any],
) -> list[str]:
    """构建幂等重放轮次的统一 SSE 帧序列。"""
    accepted = {
        "client_message_id": client_msg_id,
        "user_message_id": user_msg_id,
        "phase": replayed.get("turn_phase", "completed"),
        "idempotent_reused": True,
    }
    frames = [emitter.frame("accepted", "turn.accepted", accepted, compat_fields=accepted)]
    if replayed.get("reply"):
        frames.append(
            emitter.frame(
                "session.message.completed",
                "session.message.completed",
                {
                    "delivery_mode": "snapshot",
                    "message_id": replayed.get("message_id"),
                    "role": "assistant",
                    "cumulative_text": replayed["reply"],
                    "intent": replayed.get("intent", "answer"),
                    "routing": replayed.get("routing"),
                },
                task_id=replayed.get("task_id"),
            )
        )
    if replayed.get("task_created") and replayed.get("task_id"):
        task_info = {"task_id": replayed["task_id"], "task_phase": replayed.get("task_phase")}
        frames.append(
            emitter.frame("task_created", "task.created", task_info, compat_fields=task_info, task_id=replayed["task_id"])
        )
    done_payload = {
        "turn_id": emitter.turn_id,
        "task_id": replayed.get("task_id"),
        "phase": replayed.get("turn_phase", "completed"),
        "last_event_id": emitter.seq + 1,
    }
    frames.append(
        emitter.frame("done", "stream.done", done_payload, compat_fields=replayed, task_id=replayed.get("task_id"))
    )
    return frames


def build_context_resolving_payload(raw_ctx: Any) -> dict[str, Any]:
    """构造 `context.resolving` 事件标准载荷。"""
    if not isinstance(raw_ctx, dict):
        return {"route": "", "requested_ref_count": 0, "has_directory_scope": False}
    extra_cnt = len(raw_ctx.get("extra_refs") or [])
    sel_cnt = len(raw_ctx.get("selected_resource_ids") or [])
    return {
        "route": str(raw_ctx.get("route") or ""),
        "requested_ref_count": extra_cnt + sel_cnt,
        "has_directory_scope": bool(raw_ctx.get("scope_descriptors") or raw_ctx.get("collection_id")),
    }


def build_context_resolved_payload(page_ctx: dict[str, Any]) -> dict[str, Any]:
    """构造 `context.resolved` 事件标准载荷。"""
    return {
        "resolved_count": len(page_ctx.get("resolved_resources") or []),
        "rejected_count": len(page_ctx.get("rejected_ids") or []),
        "stale_count": int(page_ctx.get("stale_count") or (1 if page_ctx.get("stale_warning") else 0)),
        "omitted_count": int(page_ctx.get("omitted_count") or 0),
        "max_scope": int(page_ctx.get("max_scope") or 0),
        "knowledge_retrieval": str(page_ctx.get("knowledge_retrieval") or "auto"),
    }


def build_rag_diagnostic_events(rag_diag: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """将 RAG 检索诊断元数据转换为标准事件序列（degraded / completed）。"""
    events: list[tuple[str, dict[str, Any]]] = []
    if rag_diag.get("degraded_reason"):
        events.append(
            (
                "rag.retrieval.degraded",
                {
                    "retrieval_mode": rag_diag.get("retrieval_mode", "degraded"),
                    "degraded_reason": rag_diag.get("degraded_reason"),
                    "vector_status": rag_diag.get("vector_status", "unavailable"),
                    "rerank_status": rag_diag.get("rerank_status", "skipped"),
                },
            )
        )
    if rag_diag.get("retrieval_mode") not in {"skipped", "denied"}:
        events.append(
            (
                "rag.retrieval.completed",
                {
                    "retrieval_mode": rag_diag.get("retrieval_mode", ""),
                    "embedding_model": rag_diag.get("embedding_model", ""),
                    "rerank_model": rag_diag.get("rerank_model", ""),
                    "vector_available": bool(rag_diag.get("vector_available")),
                    "raw_hit_count": int(rag_diag.get("raw_hit_count") or 0),
                    "assembled_hit_count": int(rag_diag.get("assembled_hit_count") or 0),
                    "stage_timings_ms": rag_diag.get("stage_timings_ms") or {},
                },
            )
        )
    return events


def build_usage_event_payload(result: Any) -> dict[str, Any]:
    """构造 `usage.updated` 事件标准载荷。"""
    return {
        "input_tokens": int(getattr(result, "input_tokens", 0)),
        "output_tokens": int(getattr(result, "output_tokens", 0)),
        "cached_tokens": int(getattr(result, "cached_tokens", 0)),
        "reasoning_tokens": int(getattr(result, "reasoning_tokens", 0)),
        "total_tokens": int(getattr(result, "input_tokens", 0)) + int(getattr(result, "output_tokens", 0)),
        "estimated_cost_usd": float(getattr(result, "estimated_cost", 0.0)),
        "actual_billed_cost_usd": getattr(result, "actual_billed_cost", None),
        "usage_source": str(getattr(result, "usage_source", "estimated")),
        "attempt_id": getattr(result, "attempt_id", None),
    }
