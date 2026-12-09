# Test Results (Local Candidate)

Environment: macOS, Python 3.14 backend venv, PostgreSQL 16 container `atp-v2-postgres` (port 5433), Redis container `atp-v2-redis` (port 6380). Run date: 8 December 2026. All results are local; server results are in `server-acceptance.md`.

## Repository Quality Gate (`python3 scripts/quality_gate.py`)

| Step | Result |
| :--- | :--- |
| 1. Ruff static checks and complexity | PASS |
| 2. Import Linter boundaries | PASS |
| 3. Frontend/backend cycle check | PASS |
| 4. Naming, line counts, function length | PASS (after moving one new test into `tests/agents/test_session_skill_budget.py`; first run flagged a 501-line test file) |
| 5. Syntax and dead imports | PASS |
| 6. Forbidden dependencies and license ledger | PASS |
| 7. OpenAPI contract consistency | PASS |
| 8. Frontend TS / ESLint / unit tests | PASS |
| 9. Alembic upgrade/downgrade and empty DB init | PASS |
| 10. Backend full pytest | PASS: `211 passed, 8 warnings in 822.80s` |

After the full run, only a test was moved between files. `quality_gate.py --fast` (steps 1–8) then passed again, and the two affected test files passed on their own (`9 passed`).

### Failures found and resolved during verification

| Test | Cause | Resolution |
| :--- | :--- | :--- |
| `test_f2_mcp_local_policy_overrides_advisory_readonly_hint` | Test unpacked 2 values; `resolve_mcp_tool_policy` returns `(requires_approval, risk, timeout_seconds)` | Test updated to the 3-tuple and asserts the 30 s default |
| `test_l04_..._redis_lock`, `test_lost_dispatch_...`, `test_f4_..._crash_reservation_recovery` | Redis on 127.0.0.1:6380 was not running (`Connection refused`) | Started `atp-v2-redis`; all three pass. Not code defects |

### Re-run after list paging fixes (inbox, approvals, pipeline tabs)

Steps 1–9 PASS. Step 10: `4 failed, 211 passed in 2314.07s`. The host load average reached 65 during this run. All four failures were timeouts (`timed_out` script run, `docker images` 5 s timeout, RQ worker subprocess timeout):

- `test_superagent_model_runtime.py::test_model_script_commits_and_checks_real_http_contract`
- `test_superagent_rq_and_oci_safeguards.py::test_v4_oci_compose_default_deny_and_timeout_cleanup`
- `test_superagent_rq_and_oci_safeguards.py::test_v4_multiprocess_rq_workers_contention_and_stale_claim_fencing`
- `test_superagent_sandbox_budget_and_artifacts.py::test_f3_oci_isolation_proves_rootfs_network_nonroot_and_symlink_blocks`

Re-running these four once load dropped gave `4 passed in 57.44s`. None of them touch the changed files. New tests: `tests/agents/test_inbox_paging.py` (3 passed), `tests/test_pipeline_list_paging.py` (1 passed).

## Frontend Build

`npm run build`: success (`✓ built`). The only warning is the existing rolldown note about the `"use no memo"` module directive.

## Feature Test Coverage Added on This Branch

| File | Tests | Covers |
| :--- | :---: | :--- |
| `backend/tests/agents/test_realtime_streaming_events.py` | 8 | Envelope, native deltas, non-streaming state, fallback reset, heartbeat/lease, cancel, tail/`before_id`/`cursor.expired` |
| `backend/tests/agents/test_tools_skills_context_scope.py` | 9 | Live tool events/timeouts, payload redaction, Skill budget, RAG diagnostics, Supervisor read-only tools, scope descriptors, cross-project rejection |
| `backend/tests/agents/test_session_skill_budget.py` | 1 | Legacy session Skill prompt uses token budget with explicit truncation |
| `backend/tests/agents/test_inbox_paging.py` | 3 | Inbox/approval server paging, filters, literal keyword, linked-approval exclusion, expiry, non-member 404 |
| `backend/tests/test_pipeline_list_paging.py` | 1 | Schedule event and delivery paging, totals, pipeline filter, non-member 404 |
| `backend/tests/agents/test_admin_lifecycle_and_ops.py` | 4 | Model/MCP/Skill lifecycle, references, paged tool logs, B4–B6 endpoints |
| `backend/tests/test_management/test_safe_api_matching_and_import.py` | 5 | Full-index matching, case-sensitive routes, preview digest, per-sheet mapping, portable export |
| `frontend/src/domains/agent-workbench/api/sseActivityReducer.test.mjs` | — | Delta/snapshot reconciliation and dedup in the activity reducer |

Provider calls in these tests use Pydantic AI `FunctionModel`/`TestModel`. They verify platform event production and ordering, not real provider streaming.

## Browser Journeys, Screenshots, Performance

| Item | Status |
| :--- | :--- |
| Chromium/Firefox/WebKit journeys A-01..A-05, B-01..B-04 | NOT TESTED |
| Light/dark, 1024/1440/1920 px layouts | NOT TESTED |
| `screenshots/` (mid-tool, parallel worker, multi-select, edit, conflict) | NOT PRODUCED |
| 300-API / 2,000-case / 2,000-row workloads on representative hardware | NOT TESTED |
| Workbench task list request cost | Before: 1 request returning up to 100 tasks, filtered on the client. After: 1 request with `page_size=30` plus 1 with `page_size=1` for the default task, and one more request per "load more" or search. Timing not measured. |
