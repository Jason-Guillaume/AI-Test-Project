# Implementation Record (A0–A7, B0–B7)

- **Branch**: `feature/v2-realtime-operational-excellence`
- **Baseline**: `5791b99` (`rebuild/v2`, 8 December 2026)
- **Event lifecycle, IDs, replay, privacy and capability fallback**: see [event-contract.md](./event-contract.md). This file records ownership, what changed, and dependency decisions.

## 1. Delivery Waves and Ownership

Work was split into non-overlapping file ownership per author (see `findings-track-a.md` §3). Shared files (`frontend/openapi.json`, `frontend/src/api/schema.d.ts`, `frontend/nginx.conf`) were changed by a single integration commit each.

| Commit | Track | Scope |
| :--- | :--- | :--- |
| `5c5b855` | A+B | Baseline audit, operation matrix, event contract |
| `1419d6a` | B0–B1, B4–B6 (BE) | Admin AI lifecycle (model edit/key rotation/probes/references/archive, MCP edit/delete/discovery diff/debug, Skill import/export/references/delete, paged tool logs), Web/Security/Data Factory/Mock operational endpoints |
| `38774ba` | B2–B3 (BE) | Safe API matching preview/confirm, per-sheet headers and mappings, preview digest guard, portable export columns, formula-prefix protection |
| `d72cf0a` | A0–A1, A6, B7 (BE) | Native Pydantic AI event streaming, unified envelope, independent heartbeat and lease renewal, turn cancel endpoint, bounded tail/`before_id` history, `cursor.expired`, paged tasks/conversations |
| `cb1a712` | A2–A5 (BE) | Live `tool.started/completed/failed/timeout`, token-budgeted Skill loading, RAG diagnostics events, Supervisor read-only toolset, typed multi-asset scope descriptors |
| `cc3f84c` | A (BE) | Review fixes: cancel leak, duplicate tool events, single-track RAG/context, MCP policy timeouts, milestone commits |
| `31b6256` | Integration | Regenerated OpenAPI and TS schema |
| `1f37b3b` | B2–B3, A5 entry (FE) | Auto-bind preview modal, rebind/unbind, case API links bar, multi-file/multi-sheet import, scoped export, "AI 分析" entry points |
| `0c4706a` | B1 (FE) | Admin AI pages and modals |
| `e781f91` | B4–B6 (FE) | Web UI, Security, Data Factory, Mock workflows |
| `01044f9` | A1, A5–A7, B7 (FE) | SSE frame parser with `id:`, activity reducer, `ThoughtChain` timeline, multi-select context picker reusing `ApiCollectionTree`, paged My Tasks and conversation history |
| (this change) | A2, B7 | Legacy session Skill prompt uses the token-budget loader; workbench task list uses server pagination |

## 2. Residual Fixes in This Change

1. **Legacy session Skill slicing (A2)**: `run_persistence.assemble_system_prompt` still sliced `markdown_content[:3000]`. It now calls `skill_budget_loader.load_skills_within_budget`, which trims by tokens and appends an explicit truncation marker. Skills skipped for budget stay in the on-demand index. Test: `backend/tests/agents/test_session_skill_budget.py`.
2. **Workbench task list (B7)**: `AgentWorkbenchPage` loaded `listTasks(limit=100)` and filtered on the client, so the count and search only covered the first 100 tasks. The new `WorkbenchTaskList` uses `GET .../superagent/tasks/paged` with server keyword search, server `total`, and "load more". The default active task comes from a `page_size=1` query, independent of the search box.
3. **Stale test**: `test_f2_mcp_local_policy_overrides_advisory_readonly_hint` unpacked two values after `resolve_mcp_tool_policy` gained `timeout_seconds`. The test now unpacks and asserts the 30 s default.

## 3. Dependencies and Licenses

- No new backend or frontend dependency. `backend/requirements.txt` and `frontend/package.json` are unchanged against `5791b99`.
- Reused existing packages: `pydantic-ai-slim 2.77.0` native events (`run_stream_events`, `event_stream_handler`), `@ant-design/x 1.5.0` (`ThoughtChain`, MIT, already installed), Ant Design `Upload.Dragger`, TanStack Query `useInfiniteQuery`.
- AG-UI and assistant-ui were used only as design references; no code was copied.

## 4. Known Deferrals (owner decision required)

| Item | Status | Reason |
| :--- | :--- | :--- |
| `HumanInboxPage` list `limit` without total | Deferred (P2) | Small bounded list; not in the P0/P1 set |
| Pipeline run/delivery logs, report trend `limit` caps | Deferred (P2) | Outside the named B7 lists |
| External (server-side) Nginx SSE config | BLOCKED | Not in the repository; see `server-acceptance.md` |
| Browser journeys and screenshots | NOT TESTED | See `test-results.md` |
