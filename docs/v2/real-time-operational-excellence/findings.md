# Consolidated Source Audit Findings (Baseline `5791b99`)

- **Repository**: `Jason-Guillaume/AI-Test-Project` (`rebuild/v2`)
- **Verified Baseline SHA**: `5791b99b57777fbdd8c09ddcfc7bfbf3a31f7db5` (8 December 2026, 0 ahead / 0 behind `origin/rebuild/v2`)
- **Integration Branch**: `feature/v2-realtime-operational-excellence`
- **Verified Runtime Versions**:
  - Backend: `pydantic-ai 2.77.0`, `fastapi 0.141.1`, `sqlalchemy 2.0.54` (`backend/.venv/bin/python`)
  - Frontend: `react ^18.3.1`, `antd ^5.21.6`, `@ant-design/pro-components ^2.8.10`, `@ant-design/x 1.5.0` (already installed)
- **Detailed Track Reports**:
  - Track A (A0–A7): [findings-track-a.md](./findings-track-a.md) & [event-contract.md](./event-contract.md)
  - Track B (B0–B7): [findings-track-b.md](./findings-track-b.md) & [operation-matrix.md](./operation-matrix.md)

---

## Executive Summary of Source-Confirmed P0 / P1 Gaps

### Track A — Real-Time Agent Experience (A0–A7)
1. **[P0] Non-incremental streaming & divergent SSE protocols**: `role_runtime.py:180-188` emits cumulative `draft.reply` snapshots as `"token"` rather than genuine incremental `TextPartDelta` events via `pydantic_ai 2.77.0` `run_stream_events`/`iter`; non-streaming providers emit no explicit capability state (`role_runtime.py:168-176`); model fallback does not emit `attempt_id` reset (`role_runtime.py:259-265`). Three inconsistent SSE protocols exist (`conversation_router.py`, `streaming.py`, `event_store.py`).
2. **[P0] Lease coupling & missing heartbeat**: `conversation_router.py:95-128` only renews the 180s turn lease inside `on_token` and has no independent SSE heartbeat; `frontend/nginx.conf:92-121` only disables buffering/gzip on legacy `/agent-sessions/{id}/stream`, leaving `/superagent/*` SSE routes buffered under `location /api/`.
3. **[P0] Post-run batched tools, silent 3000-char skill slicing, discarded RAG diagnostics & toolless Supervisor**: `toolset_builder.py:181,252` and `worker_model.py:150-154` batch tool events post-run without `tool.started`/`call_id`/`duration_ms`; `worker_model.py:110-114` slices skills at `[:3000]` chars; `task_context.py:158` discards `task_knowledge_with_diagnostics`; `conversation_service.py:117` and `supervisor_service.py:108` construct Supervisor without read-only tools.
4. **[P0] Silent 20-item context truncation & single-select picker**: `context_resolver.py:176` truncates `extra_refs[:20]` silently; `ContextPickerPopover.tsx:88` closes after 1 selection and does not reuse `ApiCollectionTree`.
5. **[P0] Task event history restoration bug**: `useTaskEventStream.ts:114-118` fetches the *oldest* 300 events (`after_id: 0`) instead of a bounded latest tail + older pagination, and SSE readers ignore `id:` / `cursor.expired`.

### Track B — Platform Operational Excellence (B0–B7)
1. **[P0] Admin AI lifecycle gaps**: `ModelsManagementPage.tsx:69-70` sends deprecated pricing fields and lacks Edit, key rotation, separate capability probes, reference impact, and Delete/Archive; `McpManagementPage.tsx` lacks Edit, Delete, discovery diff, and tool debug; `SkillsManagementPage.tsx` lacks drag/drop bundle import/export preview/conflict handling, publish revision, and Delete; `ToolsManagementPage.tsx:38` caps logs at 80 (`governance_router.py:86-100`).
2. **[P0] Unsafe API matching**: `api_case_matcher.py:141-151` filters by `api_definition_id` before indexing (hiding competing candidates); `normalize_api_path` (`51-63`) lowercases and strips trailing slashes; `ApiLinkedCasesPanel.tsx:66-73` defaults `set_case_type_api: true` without preview/digest lock.
3. **[P0] Multi-sheet XLSX & import digest gaps**: `xlsx_sheet_reader.py:164-194` forces a single `header_row` and merged headers across sheets; `TestCaseImportModal.tsx:52,128` is single-file only without `preview_digest` lock; `native_workbook.py:38-55` omits portable API link columns (`api_method`, `api_path`).
4. **[P0] Client-truncated lists**: `MyTasksPage.tsx:64,70` hardcodes 100 tasks / 50 jobs (`superagent_router.py:43-51` lacks server pagination); `conversation_router.py:134-143` caps conversations at 100 without `total`.
5. **[P1] Operational page gaps**: `WebTestingPage.tsx` (Page Object edit, Auth edit, cancel run, unsaved guard, runtime status), `SecurityTestingPage.tsx` (Scan edit, active-scan approval, cancel run, engine status), `DataFactoryPage.tsx` (template edit/delete/clone, pool import/export, history), `MockServicePage.tsx` (scenarios & paginated logs), `AgentsManagementPage.tsx` & `TeamsManagementPage.tsx` (dependency summaries).

## Evidence Boundary
- All items above are **source-confirmed** from baseline `5791b99`.
- Live server Nginx buffering, external LLM provider streaming TTFT, and real browser journeys are **NOT TESTED** as of Stage 0 and will be explicitly tracked in `test-results.md` and `server-acceptance.md`.
