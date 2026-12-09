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
3. **Human Inbox (B7)**: the page loaded up to 200 inbox items and 100 tool approvals, then filtered by status, type and keyword in the browser, so filters and the pending count ignored older rows. New `GET .../superagent/inbox/paged` and `GET .../agent-approvals/paged` (`inbox_router.py`, `inbox_service.py`) filter in SQL, return `total` and an unfiltered `pending_total`, and the approvals route excludes approvals already linked to an inbox item. Keyword `%`/`_` are escaped. The page uses `useHumanInboxLists` with per-list pagination. Tests: `backend/tests/agents/test_inbox_paging.py`.
4. **Pipeline schedule events and Feishu deliveries (B7)**: both tabs paged 5 rows at a time on the client over the latest 30 events / 50 deliveries. New `.../schedule-events/paged` and `.../pipeline-deliveries/paged` share the existing query code and return `PaginatedResponse`; the tabs show server totals. Tests: `backend/tests/test_pipeline_list_paging.py`.
5. **Stale test**: `test_f2_mcp_local_policy_overrides_advisory_readonly_hint` unpacked two values after `resolve_mcp_tool_policy` gained `timeout_seconds`. The test now unpacks and asserts the 30 s default.

## 3. Dependencies and Licenses

- No new backend or frontend dependency. `backend/requirements.txt` and `frontend/package.json` are unchanged against `5791b99`.
- Reused existing packages: `pydantic-ai-slim 2.77.0` native events (`run_stream_events`, `event_stream_handler`), `@ant-design/x 1.5.0` (`ThoughtChain`, MIT, already installed), Ant Design `Upload.Dragger`, TanStack Query `useInfiniteQuery`.
- AG-UI and assistant-ui were used only as design references; no code was copied.

## 4. Known Deferrals (owner decision required)

| Item | Status | Reason |
| :--- | :--- | :--- |
| Report trend `limit` (default 20, max 100) | Kept by design | It is the chart window of the latest N points, not a list with missing rows |
| Pipeline run list `limit=50` (run history and "已发布 Allure 在线报告" table) | Open (P2) | Same client-pagination pattern; not yet converted |
| Old list routes (`/superagent/inbox`, `/agent-approvals`, `/schedule-events`, `/pipeline-deliveries`) | Kept | Additive compatibility; no frontend caller uses them for the inbox or pipeline tabs any more |
| External (server-side) Nginx SSE config | BLOCKED | Not in the repository; see `server-acceptance.md` |
| Browser journeys and screenshots | NOT TESTED | See `test-results.md` |
