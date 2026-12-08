# Unified Real-Time Event Contract (Track A)

- **Baseline**: `feature/v2-realtime-operational-excellence` (`5791b99`)
- **Schema Version**: `1.0`
- **Scope**: Unifies SSE and persisted event envelopes across primary conversation streaming (`POST /projects/{project_id}/superagent/conversations/{session_id}/messages/stream`), linked task event streaming (`GET /projects/{project_id}/superagent/tasks/{task_id}/events/stream`), task event history (`GET /projects/{project_id}/superagent/tasks/{task_id}/events`), and supervisor task chat (`POST /projects/{project_id}/superagent/tasks/{task_id}/chat/stream`).

---

## 1. Unified Additive Event Envelope

Every SSE `data:` JSON payload and REST event item MUST conform to the following additive envelope. Existing fields (`id`, `worker_run_id`, `attempt_no`, `plan_version`, `trace_id`, `job_id`, `job_event_id`) are retained as additive aliases for backward compatibility with existing consumers.

```json
{
  "schema_version": "1.0",
  "event_id": "evt_000142",
  "sequence": 142,
  "project_id": 12,
  "session_id": 45,
  "turn_id": 89,
  "task_id": 31,
  "worker_id": 7,
  "attempt_id": "att_89_1",
  "timestamp": "2026-12-08T07:05:12.345678+00:00",
  "event_family": "model",
  "event_type": "session.message.delta",
  "correlation_id": "corr_45_89",
  "payload": {},

  "id": 142,
  "worker_run_id": 7,
  "attempt_no": 1,
  "plan_version": 1,
  "trace_id": "a1b2c3d4...",
  "job_id": 108,
  "job_event_id": 512
}
```

### Field Definitions

| Field | Type | Nullable | Semantics |
| :--- | :--- | :--- | :--- |
| `schema_version` | `string` | No | Contract version, fixed `"1.0"` for this release. |
| `event_id` | `string \| int` | No | Globally unique event identifier. Persisted events use monotonic DB `id` (or `"evt_<id>"` / integer `id` consistent with `Last-Event-ID`); ephemeral stream-only events use `"eph_<turn_id>_<seq>"`. |
| `sequence` | `int` | No | Monotonically increasing sequence number within the stream scope (DB `SuperAgentEvent.id` for task streams; per-turn monotonic counter for ephemeral conversation streams). |
| `project_id` | `int` | No | Authorized project scope ID. |
| `session_id` | `int \| null` | Yes | `AgentSession.id` when bound to a conversation session. |
| `turn_id` | `int \| null` | Yes | Conversation turn / idempotency record ID (`SuperAgentIdempotencyRecord.id`). |
| `task_id` | `int \| null` | Yes | `SuperAgentTask.id` when bound to a delegated task. |
| `worker_id` | `int \| null` | Yes | `SuperAgentWorkerRun.id` (aliased as `worker_run_id`). |
| `attempt_id` | `string \| null` | Yes | Unique identifier for a single model or worker execution attempt (e.g., `"turn-89-att-1"`, `"worker-7-att-2"`). |
| `timestamp` | `string` | No | ISO-8601 UTC timestamp. |
| `event_family` | `string` | No | Coarse domain family: `"context"`, `"model"`, `"tool"`, `"delegation"`, `"human"`, `"artifact"`, `"completion"`, `"system"`. |
| `event_type` | `string` | No | Specific dotted event name (see Section 6). |
| `correlation_id` | `string` | No | End-to-end correlation ID linking conversation turn, task, workers, and `JobEvent`. |
| `payload` | `object` | No | Redacted event-specific body via `redact_sensitive_data()` / `redact_sensitive_text()`. Never contains raw secrets, tokens, or unredacted credentials. |

> **Backward Compatibility Note**: Current `SuperAgentEvent` (`backend/app/modules/agents/event_store.py:67-86`) sets both `event_type` and `event_family` to the dotted name (e.g. `"worker.started"`). Wave 2 serializers MUST preserve `event_type` as the dotted name and either map `event_family` to the coarse family (while keeping `event_type` as the canonical dotted discriminator) or update frontend/backend consumers atomically via regenerated OpenAPI types.

---

## 2. Delta vs Cumulative Reconciliation & Non-Streaming State

To eliminate the current mismatch where `role_runtime.py:181-187` emits cumulative `draft.reply` strings while `streaming.py:55-60` emits incremental `TextPartDelta` chunks:

1. **Incremental Delta Mode (Default for Streaming Models)**:
   - `payload.delivery_mode = "delta"`
   - `payload.delta_text`: genuine incremental substring from `PartStartEvent(TextPart)` or `PartDeltaEvent(TextPartDelta)` (never simulated typing or word-by-word slicing of a completed response).
   - `payload.part_index`: integer part index from Pydantic AI `PartStartEvent.index` / `PartDeltaEvent.index`.
   - `payload.content_seq`: monotonic per-attempt chunk index (`0, 1, 2, ...`).
2. **Cumulative / Snapshot Reconciliation**:
   - `payload.delivery_mode = "cumulative"` (or `"snapshot"` on `session.message.completed` / `turn.status`).
   - `payload.cumulative_text`: full authoritative text accumulated so far.
   - Frontend reconciliation rule:
     - On `delivery_mode === "delta"`: append `delta_text` to the buffer for `(turn_id, attempt_id)`.
     - On `delivery_mode === "cumulative"` or `"snapshot"`: replace the buffer for `(turn_id, attempt_id)` with `cumulative_text`.
3. **Explicit Non-Streaming State**:
   - When the resolved `ModelConfig.supports_streaming` is `false` (or `getattr(model_obj, "stream_function", True) is None`):
     - Backend MUST emit `model.attempt.started` with `payload.streaming_supported = false` and `session.non_streaming` (`payload.reason = "model_capability_disabled"`).
     - UI renders an explicit non-streaming progress state ("模型不支持流式输出，正在等待完整响应…") instead of appearing frozen, and reconciles the final text via `session.message.completed`.

---

## 3. Fallback Attempt Reset Semantics

When `run_role` (`role_runtime.py:259-267`) or `WorkerExecutor` retries or falls back from a failed primary model (`index > 0`) to a secondary `ModelConfig`:

1. Every model invocation receives a fresh `attempt_id` (e.g. `f"turn-{turn_id}-att-{attempt_index}"`) and `attempt_no`.
2. Before invoking the fallback candidate, the backend MUST emit:
   - `model.fallback.triggered` with `payload`:
     - `previous_attempt_id`, `new_attempt_id`, `attempt_no`
     - `from_model_id`, `to_model_id`, `reason_code`, `reason_message`
     - `reset_partial_output: true`
3. Frontend consumer rule:
   - Upon receiving `model.fallback.triggered` with `reset_partial_output: true` (or any `session.message.delta` with a new `attempt_id` for the same `turn_id`), the UI MUST discard any uncommitted partial `streamDraft` from `previous_attempt_id` before appending deltas for `new_attempt_id`.

---

## 4. Bounded Persistence Policy

- **Never write to PostgreSQL per token.**
- **Ephemeral Events** (streamed in-memory via `asyncio.Queue` / Redis PubSub; NOT persisted to `superagent_events`):
  - `session.message.delta`, `model.thinking.delta`, `stream.heartbeat`, `session.non_streaming`.
- **Persisted Milestone Events** (written via `emit_event()` to `superagent_events` and mirrored to `job_events` when `job_id` is present):
  - Turn & Completion: `turn.accepted`, `session.message.completed`, `usage.updated`.
  - Context & Retrieval: `context.resolved`, `rag.retrieval.completed`, `rag.retrieval.degraded`, `skill.loaded`.
  - Model & Tools: `model.attempt.started`, `model.fallback.triggered`, `tool.started`, `tool.completed`, `tool.failed`, `tool.timeout`.
  - Delegation & Lifecycle: all `task.*`, `worker.*`, `human.*`, `approval.*`, `artifact.*` events.
- **Retention & Bounds**:
  - `superagent_events` queries default to bounded pages (`limit <= 200`, max `500`).
  - `tool.started` / `tool.completed` payloads store redacted argument/result summaries (bounded to `<= 2 KB` per payload); full payloads remain in `ToolExecutionLog` / `SuperAgentArtifact`.

---

## 5. Heartbeat, Lease Renewal, Replay & Cancellation Semantics

### 5.1 Independent Heartbeat & Turn Lease Renewal

- **SSE Heartbeat**: Both conversation SSE (`conversation_router.py`) and task event SSE (`event_store.py`) MUST emit an independent heartbeat every **12–15 seconds** (`: heartbeat\n\n` or `event: stream.heartbeat`) when no other frame has been sent.
- **Nginx Read Timeout**: All SSE proxy locations MUST set `proxy_read_timeout >= 120s` (recommended `300s`–`600s`), strictly greater than the `15s` heartbeat interval, with `proxy_buffering off;` and `gzip off;`.
- **Decoupled Lease Renewal**: `conversation_router.py` MUST run lease renewal (`renew_conversation_turn_lease(turn_id, attempt_token)`) on an independent async timer (e.g., every `30s` while `runner` is active), NOT inside `on_token()`. Long tool calls or non-streaming model calls will otherwise expire the `TURN_LEASE_SECONDS = 180` lease and fail with `CONVERSATION_TURN_STALE`.

### 5.2 Replay, Cursor Pagination & Expired-Cursor Snapshot Contract

- **SSE Frame ID**: Every persisted event frame includes `id: <sequence>\n`.
- **Resume Cursor**: Clients pass `after_id=<cursor>` query parameter and/or `Last-Event-ID: <cursor>` header; server uses `max(after_id, header_cursor)`.
- **History Restoration (`GET /tasks/{task_id}/events`)**:
  - Supports `tail=true` (or `order=desc` / `before_id=<id>`) so initial mount loads the **latest** bounded window (e.g., latest 200 events) instead of `after_id=0, limit=300` (which currently fetches the *oldest* 300 events).
  - Supports `before_id=<oldest_loaded_id>` for loading older pages on demand.
- **Expired Cursor Contract**:
  - If `after_id > 0` is below the task's earliest retained event ID (due to compaction/retention) or exceeds the server's `max_event_id` (stale local storage from a reset DB):
    - Server emits `cursor.expired` (`event_family: "system"`, `payload: {"requested_after_id": ..., "earliest_available_id": ..., "latest_event_id": ..., "action": "snapshot_reset"}`).
    - Client clears `seenIdsRef`, resets cursor to `0`, fetches `getTaskDetail` + latest bounded events snapshot, and resumes streaming from `latest_event_id`.

### 5.3 Cancellation, Stop, Pause & Stream Close Semantics

| User Action | Endpoint / Mechanism | Backend Effect | Frontend Effect |
| :--- | :--- | :--- | :--- |
| **Stop Reply** (abort current conversation turn) | `POST /conversations/{id}/turns/{client_message_id}/cancel` (to be added) + `AbortController.abort()` | Marks turn/session cancelled (`mark_session_cancelled`), stops model/tool loop, preserves already-completed tasks. | Aborts fetch, clears `streaming` spinner, preserves partial/saved messages. |
| **Pause Task / Worker** | `POST /tasks/{id}/pause` or `POST /tasks/{id}/workers/{wid}/pause` | Sets `pause_requested=True`; worker pauses at next safe checkpoint and emits `worker.paused` / `task.paused`. | Updates phase tag; keeps SSE open until paused/terminal or user leaves. |
| **Cancel Task / Worker** | `POST /tasks/{id}/cancel` or `POST /tasks/{id}/workers/{wid}/cancel` | Sets `cancel_requested=True`; transitions to `cancelled`, emits `worker.cancelled` / `task.cancelled`. | Updates phase tag; SSE closes with `stream.done`. |
| **Close Stream** (navigate away / unmount) | `AbortController.abort()` only | **No mutation** to backend task or worker execution; conversation turn continues until completion or lease expiry. | Cleans up EventSource/fetch reader; cursor remains in `sessionStorage`. |

---

## 6. Event Catalog

### 6.1 Context & Retrieval (`event_family: "context"`)
- `context.resolving`: `{ "route": "...", "requested_ref_count": int, "has_directory_scope": bool }`
- `context.resolved`: `{ "resolved_count": int, "rejected_count": int, "stale_count": int, "omitted_count": int, "max_scope": int, "knowledge_retrieval": "auto|restricted|off" }`
- `rag.retrieval.started`: `{ "query_preview": str, "knowledge_base_ids": list[int] }`
- `rag.retrieval.completed`: `{ "retrieval_mode": str, "embedding_model": str, "rerank_model": str, "vector_available": bool, "raw_hit_count": int, "assembled_hit_count": int, "stage_timings_ms": dict }`
- `rag.retrieval.degraded`: `{ "retrieval_mode": str, "degraded_reason": str, "vector_status": str, "rerank_status": str }`
- `skill.index.loaded`: `{ "available_count": int, "slugs": list[str] }`
- `skill.loaded`: `{ "slug": str, "version": str, "token_cost": int, "budget_remaining": int, "source": "on_demand|pinned", "resources_count": int }`
- `skill.budget.trimmed`: `{ "slug": str, "requested_tokens": int, "allocated_tokens": int, "truncated": bool }`

### 6.2 Model & Tools (`event_family: "model"` | `"tool"`)
- `turn.accepted`: `{ "client_message_id": str, "user_message_id": int, "phase": "running|completed", "idempotent_reused": bool }`
- `model.attempt.started`: `{ "role": str, "model_config_id": int|null, "model_id": str, "provider": str, "streaming_supported": bool }`
- `model.fallback.triggered`: `{ "previous_attempt_id": str, "new_attempt_id": str, "from_model_id": str, "to_model_id": str, "reason_code": str, "reason_message": str, "reset_partial_output": true }`
- `session.non_streaming`: `{ "reason": str, "model_id": str }`
- `session.message.delta`: `{ "delivery_mode": "delta|cumulative", "delta_text": str, "cumulative_text"?: str, "part_index": int, "content_seq": int }`
- `session.message.completed`: `{ "delivery_mode": "snapshot", "message_id": int, "role": "assistant", "cumulative_text": str, "intent": str, "routing"?: dict }`
- `tool.started`: `{ "call_id": str, "tool_name": str, "tool_source": "platform|mcp", "mcp_server_id"?: int, "args_summary": dict }`
- `tool.completed`: `{ "call_id": str, "tool_name": str, "tool_source": "platform|mcp", "status": "succeeded", "duration_ms": int, "result_summary": dict }`
- `tool.failed`: `{ "call_id": str, "tool_name": str, "tool_source": "platform|mcp", "status": "failed", "duration_ms": int, "error_code": str, "error_message": str }`
- `tool.timeout`: `{ "call_id": str, "tool_name": str, "tool_source": "platform|mcp", "timeout_seconds": int, "duration_ms": int }`

### 6.3 Delegation, Human-in-the-Loop & Artifacts (`event_family: "delegation"` | `"human"` | `"artifact"`)
- Task lifecycle: `task.created`, `task.plan.generated`, `task.plan.updated`, `task.started`, `task.pause_requested`, `task.paused`, `task.resumed`
- Worker lifecycle: `worker.queued`, `worker.started`, `worker.progress` (supports `indeterminate: true` when total units unknown), `worker.retrying`, `worker.paused`, `worker.completed`, `worker.failed`, `worker.cancelled`
- Human & Approval: `human.input.required`, `human.input.submitted`, `approval.required`, `approval.approved`, `approval.rejected`
- Artifacts: `artifact.created`, `artifact.updated`, `artifact.reviewed`, `artifact.committed`

### 6.4 Completion & System (`event_family: "completion"` | `"system"`)
- `usage.updated`: `{ "input_tokens": int, "output_tokens": int, "cached_tokens": int, "reasoning_tokens": int, "total_tokens": int, "estimated_cost_usd": float, "actual_billed_cost_usd": float|null, "usage_source": str }`
- `task.completed`, `task.failed`, `task.cancelled`
- `stream.heartbeat`: `{ "server_time": str }` (or SSE comment `: heartbeat\n\n`)
- `cursor.expired`: `{ "requested_after_id": int, "earliest_available_id": int, "latest_event_id": int, "action": "snapshot_reset" }`
- `stream.done`: `{ "turn_id"?: int, "task_id"?: int, "phase": str, "last_event_id"?: int }`
- `stream.error`: `{ "code": str, "message": str, "recoverable": bool }`
