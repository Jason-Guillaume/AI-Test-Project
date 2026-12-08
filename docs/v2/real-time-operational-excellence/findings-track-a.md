# Track A Source Audit Findings (A0–A7)

- **Baseline Commit**: `5791b99` (`feature/v2-realtime-operational-excellence` based on `rebuild/v2`)
- **Audit Scope**: Backend `backend/app/modules/agents/`, Frontend `frontend/src/domains/agent-workbench/`, `frontend/src/domains/api-testing/components/ApiCollectionTree.tsx`, `frontend/nginx.conf`, `pydantic_ai 2.77.0`, and `@ant-design/x 1.5.0`.
- **Epistemic Discipline**: Every finding below is strictly classified as **Source-Confirmed Fact** (with exact `file:line` or command output) or **Inferred Runtime Risk**.

---

## 1. Verified Dependency & SDK Capabilities

### 1.1 `pydantic_ai 2.77.0` Streaming APIs (Verified in `backend/.venv/bin/python`)
- `Agent.iter(...) -> AsyncGenerator[AgentRun]`: Yields `UserPromptNode`, `ModelRequestNode`, `CallToolsNode`, `End`. `ModelRequestNode.stream(run.ctx)` and `CallToolsNode.stream(run.ctx)` yield `AgentStreamEvent` instances.
- `Agent.run_stream_events(...) -> AbstractAsyncContextManager[AgentRunEvents]`: Directly yields `PartStartEvent`, `PartDeltaEvent` (`TextPartDelta.content_delta`, `ThinkingPartDelta`, `ToolCallPartDelta`), `PartEndEvent`, `FunctionToolCallEvent` (`part`, `args_valid`), `FunctionToolResultEvent` (`part`, `content`), `FinalResultEvent`, `OutputToolCallEvent`, `OutputToolResultEvent`, and `AgentRunResultEvent`; `events.result` holds `AgentRunResult`.
- `Agent.run(..., event_stream_handler=...)` / `Agent.run_stream(..., event_stream_handler=...)`: `EventStreamHandler` signature is `Callable[[RunContext[AgentDepsT], AsyncIterable[AgentStreamEvent]], Awaitable[None]]`.
- **Key Implication**: `pydantic_ai 2.77.0` natively supports real-time incremental `TextPartDelta` AND live `FunctionToolCallEvent` / `FunctionToolResultEvent` even when `output_type` is a Pydantic `BaseModel` (verified with `TestModel` + `output_type=Out` + `@agent.tool_plain`).

### 1.2 `@ant-design/x 1.5.0` Existing Usage & Reuse Plan
- **Verified Exports** (`frontend/node_modules/@ant-design/x/es/index.d.ts:1-26`): `Actions`, `Attachments`, `Bubble`, `Conversations`, `Prompts`, `Sender`, `Suggestion`, `ThoughtChain`, `Welcome`, `XProvider`, `useXChat`, `useXAgent`, `XStream`, `XRequest`.
- **Current Usage** (`grep -rn "@ant-design/x" frontend/src/`): Only `Bubble` is imported in `frontend/src/domains/agent-workbench/components/AgentConversation.tsx:1` (the legacy session component). `ConversationMessageStream.tsx`, `ConversationComposer.tsx`, `ConversationWelcomeHero.tsx`, `ConversationSidebar.tsx`, and `TaskContextAndTraceTabs.tsx` do not use `@ant-design/x` yet.
- **Reuse Plan**:
  - `ThoughtChain`: Render compact inline activity cards (context resolution, RAG diagnostics, skill loading, tool calls, worker delegation steps) inside `ConversationMessageStream.tsx` while keeping raw tables in `TaskContextAndTraceTabs.tsx`.
  - `Bubble` / `Sender` / `Welcome` / `Prompts`: Progressively align `ConversationMessageStream`, `ConversationComposer`, and `ConversationWelcomeHero` with `@ant-design/x` primitives, preserving IME composition guards (`isComposing`) and Ant Design light/dark tokens at `>= 1024px`.

---

## 2. Source-Confirmed Code Gaps by Workstream (A0–A7)

### A0–A1: Native Streaming, Unified Event Envelope, Deltas, Heartbeat & Lease Renewal
1. **Cumulative Text Emitted as `"token"` Instead of Genuine Deltas**
   - `backend/app/modules/agents/role_runtime.py:180-188`: `_read_role_model` uses `agent.run_stream(...)` + `response.stream_output(debounce_by=None)`, extracting cumulative `getattr(draft, "reply", "")` and calling `stream.on_reply(reply)` whenever `reply != last`.
   - `backend/app/modules/agents/conversation_router.py:93-102`: `on_token(text)` publishes `publish("token", {"reply": text})` (cumulative string).
   - `frontend/src/domains/agent-workbench/hooks/useConversationSession.ts:138`: `onToken: (text) => setStreamDraft(text)` overwrites `streamDraft` with the full cumulative string.
2. **No Explicit Non-Streaming State**
   - `backend/app/modules/agents/role_runtime.py:168-176`: When `getattr(model_obj, "stream_function", True) is None`, it silently runs `agent.run(...)` and calls `stream.on_reply(reply)` once at the end without emitting a non-streaming indicator event.
3. **Three Divergent SSE Protocols & Missing Envelope Fields**
   - `conversation_router.py:60-128`: Emits `accepted`, `token`, `task_created`, `done`, `error` — lacks `event_id`, `sequence`, `attempt_id`, `timestamp`, `event_family`, `correlation_id`, `schema_version`.
   - `streaming.py:42-226`: Emits `meta`, `delta`, `tool_call`, `tool_result`, `approval_required`, `usage`, `done` (`"[DONE]"`), `error` — used for legacy session stream, not unified with `conversation_router.py` or `event_store.py`.
   - `supervisor_stream.py:34-56`: Emits `: connected`, `delta`, `completed`, `error`, `: heartbeat` (12s).
   - `event_store.py:67-93`: `serialize_event_envelope` emits `event_id`, `id`, `event_type` (set to `ev.event_family`), `event_family`, `project_id`, `task_id`, `session_id`, `worker_run_id`, `job_id`, `job_event_id`, `correlation_id`, `attempt_no`, `plan_version`, `trace_id`, `timestamp`, `payload` — lacks `turn_id`, `attempt_id`, `sequence`, `schema_version`.
4. **Lease Renewal Coupled to `on_token` & Missing Heartbeat in Conversation SSE**
   - `conversation_router.py:95-101`: `renew_conversation_turn_lease(turn_id, attempt_token)` is only invoked inside `on_token()` when `(now_m - last_renew[0]) >= 30.0`.
   - `conversation_router.py:124-128`: `await queue.get()` has no timeout and emits no `: heartbeat\n\n`.
   - **Inferred Runtime Risk**: If a model thinks or executes tools for `> 180s` (`TURN_LEASE_SECONDS = 180` in `conversation_turns.py:30`) without emitting tokens, the lease will expire and fail with `CONVERSATION_TURN_STALE`, or Nginx will close the idle connection at `60s`.
5. **Fallback Attempt Does Not Reset Partial Streamed Output**
   - `role_runtime.py:259-265`: `for index, cfg in enumerate(candidates[:4])` retries/falls back with the same `RoleStream` instance; no `attempt_id` or reset event is emitted before trying `index > 0`.

### A2–A4: Tools, Skills, RAG, Supervisor Read-Only Tools & Delegation Timeline
1. **Tool Events Batched Post-Execution Instead of Real-Time**
   - `toolset_builder.py:181,252`: `_make_platform_handler` and `_make_mcp_handler` only append to `deps.tool_events` *after* tool completion; no `tool.started` event is emitted, and `call_id` / `duration_ms` are absent from `deps.tool_events`.
   - `worker_model.py:150-154`: `emit_event` for `tool.completed` / `tool.failed` is only called inside `_build_worker_output_payload` *after* `run_role` returns.
   - `conversation_router.py` / `role_runtime.py`: Conversation turns do not emit `tool.started` / `tool.completed` / `tool.failed` to the SSE stream at all.
2. **SkillManager Silent 3000-Char Slicing**
   - `worker_model.py:110-114`: `loaded = [{"slug": skill.slug, "version": skill.version, "content": skill.markdown_content[:3000]} ...]` silently truncates `markdown_content` at 3000 chars.
   - `worker_model.py:222`: `"skill_documents": render_context({"items": skills}, 1600)["items"]` further drops/budgets skills silently at 1600 tokens without emitting `skill.loaded` or `skill.budget.trimmed` diagnostics.
3. **RAG Diagnostics Discarded by Conversation & Worker**
   - `task_context.py:85-161`: `task_knowledge_with_diagnostics` computes rich diagnostics (`retrieval_mode`, `embedding_model`, `rerank_model`, `vector_available`, `vector_status`, `rerank_status`, `degraded_reason`, `stage_timings_ms`, `raw_hit_count`, `assembled_hit_count`), but `task_knowledge()` (`task_context.py:158-161`) discards `diag`.
   - `conversation_service.py:103` and `worker_model.py:84` call `task_knowledge(...)` and never emit `rag.retrieval.completed` or `rag.retrieval.degraded` events.
4. **Supervisor Has Zero Tools Attached**
   - `conversation_service.py:117` and `supervisor_service.py:108`: Both instantiate `Agent(system_prompt=system_prompt, output_type=SupervisorOutput)` with no `toolsets`. Supervisor cannot call read-only paged discovery/detail tools (`query_apis`, `get_api_definition`, `query_test_cases`, `search_knowledge`, `get_run_results`, `query_reports`, `list_jobs`) on demand.

### A5: Multi-Asset & Directory Context
1. **Silent 20-Item Truncation in `extra_refs`**
   - `context_resolver.py:176`: `for ref in extra_refs[:20]:` silently drops any references beyond index 20 with no `omitted_count` or diagnostic notice.
   - `context_resolver.py:33-42`: `_safe_int_ids` caps at `[:50]`.
   - No typed directory/collection scope descriptor (`collection_id`, `recursive`, `exclusions`, `filter`, `digest`) exists in `context_resolver.py`.
2. **Single-Select Auto-Closing `ContextPickerPopover`**
   - `ContextPickerPopover.tsx:88`: `handleSelect` calls `setOpen(false)` immediately after attaching 1 item, forcing users to reopen the popover for every asset.
   - `ContextPickerPopover.tsx:32`: `api_definition` uses a flat `RemoteResourceSelect` instead of reusing `ApiCollectionTree` (`frontend/src/domains/api-testing/components/ApiCollectionTree.tsx`), and there is no multi-select summary panel inside the popover.

### A6–A7: Resilience, History Restoration, Nginx SSE & Workbench UX
1. **Task Event History Restoration Fetches Oldest 300 Events**
   - `useTaskEventStream.ts:114-118`: Calls `superagentApi.listTaskEvents(projectId, taskId, { after_id: 0, limit: 300 })`.
   - `event_store.py:190-191`: `list_task_events` orders `SuperAgentEvent.id.asc().limit(safe_limit)`, returning the *oldest* 300 events and missing newer events if total > 300. No `before_id` / `tail` pagination or `cursor.expired` snapshot reset exists.
2. **SSE Frame Parsers Ignore `id:` Field**
   - `conversationApi.ts:198-206` (`parseSseFrames`) and `eventStreamReader.ts:118-126` (`readFrames`) only parse `event:` and `data:`, ignoring `id:`.
3. **Nginx SSE Routes Fall Through to Buffered `/api/`**
   - `frontend/nginx.conf:92-100`: `proxy_buffering off; proxy_read_timeout 600s;` is ONLY configured for legacy `^/api/v1/projects/[0-9]+/agent-sessions/[0-9]+/stream$`.
   - `frontend/nginx.conf:113-121`: SuperAgent SSE endpoints (`/superagent/conversations/{id}/messages/stream`, `/superagent/tasks/{id}/events/stream`, `/superagent/tasks/{id}/chat/stream`) fall through to `location /api/` (default `proxy_buffering on`, `proxy_read_timeout 60s`, `gzip on` at lines 34-49).
   - No external nginx configs exist in `deploy/` or `docker/` (verified via `find`).

---

## 3. Recommended Wave 2 File Ownership Split (Track A)

To prevent merge conflicts and maintain clean module boundaries during Wave 2 parallel execution:

### Backend Track A Split (2 Non-Overlapping Authors)
1. **Author A-Stream (`Streaming, Events, Conversation & Lease`)**:
   - Owns: `streaming.py`, `event_store.py`, `role_runtime.py`, `conversation_router.py`, `conversation_service.py`, `conversation_recovery.py`, `supervisor_stream.py`, `superagent_router.py` (SSE/events endpoints only).
   - Delivers: Unified event envelope (`event-contract.md`), `pydantic_ai` native `run_stream_events` / `iter` delta streaming + non-streaming state + fallback `attempt_id` reset, independent 15s SSE heartbeat + 30s background lease renewal, `turn/{id}/cancel` endpoint, bounded `tail`/cursor event history + `cursor.expired` handling.
2. **Author A-Context (`Tools, Skills, RAG, Planner & Supervisor Tools`)**:
   - Owns: `toolset_builder.py`, `tool_registry.py`, `platform_tool_handlers.py`, `skill_manager.py`, `context_resolver.py`, `task_context.py`, `worker_model.py`, `supervisor_service.py`, `task_planner.py`.
   - Delivers: Real-time `tool.started` / `tool.completed` / `tool.failed` / `tool.timeout` hooks via `AgentRunDeps` event sink, token-budgeted `SkillManager` on-demand loading (removing `[:3000]` slicing), `task_knowledge_with_diagnostics` emission, read-only paged discovery/detail toolset for Supervisor, typed multi-asset & directory scope in `context_resolver.py` (removing `[:20]` silent truncation).

### Frontend Track A Split (2 Non-Overlapping Authors)
1. **Author A-FE-Stream (`API, SSE Readers, Hooks & Nginx`)**:
   - Owns: `frontend/nginx.conf`, `frontend/src/domains/agent-workbench/api/conversationApi.ts`, `eventStreamReader.ts`, `superagentTypes.ts`, `hooks/useTaskEventStream.ts`, `hooks/useConversationSession.ts`.
   - Delivers: Unified envelope parsing, delta/cumulative/fallback-reset reconciliation, `cursor.expired` snapshot recovery, latest-bounded + older-page event restoration, `stop reply` vs `close stream` separation, and Nginx SSE location blocks (`proxy_buffering off`, `gzip off`, `proxy_read_timeout 600s`).
2. **Author A-FE-UI (`Context Picker, ThoughtChain, Workbench UX`)**:
   - Owns: `frontend/src/domains/agent-workbench/components/ContextPickerPopover.tsx`, `ConversationMessageStream.tsx`, `ConversationComposer.tsx`, `TaskContextAndTraceTabs.tsx`, `WorkerExecutionPanel.tsx`, `AgentWorkbenchPage.tsx`, `TaskComposerPage.tsx`.
   - Delivers: Multi-select `ContextPickerPopover` reusing `ApiCollectionTree` without auto-closing, `@ant-design/x` `ThoughtChain` / `Bubble` / `Sender` integration, light/dark + `>= 1024px` responsiveness, and entry points from API tree / case list / case detail.

> **Shared Infrastructure Rule**: Any `models.py` / Alembic migration or `openapi.json` + `schema.d.ts` regeneration is coordinated centrally after backend schemas stabilize.
