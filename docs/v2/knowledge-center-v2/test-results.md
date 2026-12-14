# Knowledge Center V2 Hardening — Acceptance Test Results (AC01–AC28)

> **Tested Implementation SHA:** `a3829f60c2925d4e8d226a43bda7304f7061a2a4`  
> **Branch:** `feature/knowledge-center-v2-hardening` (verified ancestor: `dbaf70d` & `5e7570c`)  
> **Alembic Head:** `harden_knowledge_summaries_idx` (30 chars <= 32, single head, 103 physical tables == ORM)  
> **Environment:** macOS / Python 3.14 (`backend/.venv`) / Node v24.22.3 / PostgreSQL 16 (pgvector) / Redis / Playwright Chromium

## 1. Fresh Complete Same-SHA Quality Gate Summary

| Gate / Suite | Command | Exit Code | Result | Duration |
|---|---|---:|---|---|
| **Full Repository Quality Gate (All 11 Checks)** | `python3 scripts/quality_gate.py` (on `a3829f6`) | **0** | **11/11 PASS**: Ruff/C901, Import Linter (`3 kept, 0 broken`), Circular Deps (0), Naming/Lines/Funcs, Syntax, Forbidden Deps, OpenAPI/TS Sync, Frontend TS/ESLint/Unit/Build, Deployment Contracts, Alembic Upgrade/Downgrade/Fresh DB, Backend Pytest (**343 passed, 0 failed**) | 21m59s |
| **Knowledge Center V1+V2 Backend Suites** | `cd backend && .venv/bin/pytest tests/knowledge/ -q` | **0** | **48 passed, 0 failed** (included in 343/343 above) | 68.40s |
| **305-Doc / 2,141-Section Benchmark** | `cd backend && .venv/bin/python scripts/benchmark_knowledge_center.py` | **0** | **PASS**: `/overview` warm p95 `31.35ms`, `/catalog` `17.48ms`, `/sections` `19.11ms`, `/content` `12.32ms`, `/evidence/resolve` `15.33ms`, `/summary-jobs/preview` `55.91ms`, `llm_calls=0`, `peak_rss_mb=387.62` | 12s |
| **Legacy Ambiguous Citation Dry-Run** | `cd backend && .venv/bin/python scripts/repair_legacy_summaries.py --dry-run` | **0** | **PASS**: `dry_run=true, scanned=0, updated=0`, 0 LLM calls | <1s |
| **Playwright Chromium Full-Stack E2E** | `E2E_BASE_URL="http://127.0.0.1:5175" npx playwright test e2e/knowledge-center.spec.ts --browser=chromium` | **0** | **1 passed**, `pageErrors=0`, `consoleErrors=0`, 0 horizontal overflow at **1440 / 1024 / 390 / 320 px** (including shared `PlatformLayout` header) | 13.9s |
| **Playwright Firefox / WebKit** | `npx playwright test --browser=firefox / webkit` | — | **NOT RUN** (local Playwright binaries `firefox-1555` / `webkit-2370` not installed) | — |
| **Authorized Target Server Acceptance** | `server-acceptance.md` (SA-01~SA-11) | — | **NOT RUN** (requires separate authorized server window & budget) | — |

## 2. AC01–AC28 Acceptance Matrix

| ID | Scenario | Status | Verified Test / Evidence Reference |
|---|---|---|---|
| AC01 | Collision-safe `ev2:` identity & merge (model + fallback) | **PASS** | `tests/knowledge/test_v2_evidence_lifecycle.py` |
| AC02 | CJK/emoji/combining marks block-relative offset & hash round-trip | **PASS** | `tests/knowledge/test_v2_evidence_lifecycle.py` |
| AC03 | Legacy ambiguous citations dry-run & `--apply` invalidation (0 LLM) | **PASS** | `tests/knowledge/test_v2_evidence_lifecycle.py` & `scripts/repair_legacy_summaries.py` |
| AC04 | Soft/hard delete & restore isolation across all normal read surfaces | **PASS** | `tests/knowledge/test_v2_evidence_lifecycle.py`, `test_security_isolation.py`, `test_v2_concurrency_runtime.py` |
| AC05 | Multi-project/base isolation & role enforcement | **PASS** | `tests/knowledge/test_security_isolation.py`, `test_v2_coverage_aggregation.py` |
| AC06 | 65,000+ char section & 30,000-char single block with tail sentinel | **PASS** | `tests/knowledge/test_v2_coverage_aggregation.py` |
| AC07 | Partial partition failure / zero processed / fallback / cancel propagation | **PASS** | `tests/knowledge/test_v2_coverage_aggregation.py` |
| AC08 | 305-document KB with batch cap 20 (denominator 305 vs selected 20) | **PASS** | `tests/knowledge/test_v2_coverage_aggregation.py`, `benchmark_knowledge_center.py` |
| AC09 | Membership changes & rejected child summary non-reuse | **PASS** | `tests/knowledge/test_v2_coverage_aggregation.py` |
| AC10 | Simultaneous review race in separate PG sessions + barrier | **PASS** | `tests/knowledge/test_v2_concurrency_runtime.py` (1 success + 1 HTTP 409) |
| AC11 | Concurrent revision allocation & single-current partial unique index | **PASS** | `tests/knowledge/test_v2_concurrency_runtime.py` (`uq_ksum_one_current_per_scope`) |
| AC12 | Source update during publication, cancel race & idempotency conflict | **PASS** | `tests/knowledge/test_v2_concurrency_runtime.py` |
| AC13 | Crash after partition checkpoint & recovery resume without re-billing | **PASS** | `tests/knowledge/test_v2_concurrency_runtime.py` (local checkpoint recovery PASS; cross-process hard-kill RQ worker in `server-acceptance.md` SA-05) |
| AC14 | Clean RQ worker bootstrap registration & `atp_background` routing | **PASS** | `tests/knowledge/test_v2_concurrency_runtime.py` (`app.workers.rq_worker.register_all_handlers()`) |
| AC15 | Budget caps, 12-thread concurrent reservation, uncertain timeout & unknown cost | **PASS** | `tests/knowledge/test_v2_budget_autosummary.py` |
| AC16 | Missing model, `allow_extractive_fallback=False`, 429 Retry-After, 401 non-retry | **PASS** | `tests/knowledge/test_v2_budget_autosummary.py` |
| AC17 | Full auto-summary event matrix (after-commit idempotent scheduling) | **PASS** | `tests/knowledge/test_v2_budget_autosummary.py` |
| AC18 | Grounding verification states, numeric/negation mismatch & conflicts | **PASS** | `tests/knowledge/test_v2_evidence_lifecycle.py` |
| AC19 | Opt-in hierarchical retrieval routing evaluation vs raw baseline | **PASS** | `tests/knowledge/test_v2_hierarchical_retrieval.py` (recall@5 1.00 vs 1.00, 0 LLM calls, raw citations only) |
| AC20 | Handoff tampered excerpt rejection (422), drift warning & deleted scope | **PASS** | `tests/knowledge/test_v2_hierarchical_retrieval.py` |
| AC21 | Real-API E2E Knowledge Center UI journeys | **PASS** | `frontend/e2e/knowledge-center.spec.ts` (Chromium `1 passed`, `0` errors) |
| AC22 | 1440/1024/390/320 px zero overflow (including shared header) & themes | **PASS** | `frontend/e2e/knowledge-center.spec.ts` + `docs/v2/knowledge-center-v2/screenshots/responsive-header-390.png` (Firefox/WebKit `NOT RUN`) |
| AC23 | Passive page reads & disabled summary mode (0 paid calls) | **PASS** | `test_security_isolation.py`, `benchmark_knowledge_center.py` (`llm_calls=0`) |
| AC24 | 305-doc / 2,141-section read + long-section/full-scope benchmark | **PASS** | `docs/v2/knowledge-center-v2/performance-results.md` |
| AC25 | Migration upgrade/downgrade/re-upgrade on populated & fresh DB | **PASS** | `tests/knowledge/test_migration_compat.py` & `tests/test_alembic_revisions_and_upgrade.py` |
| AC26 | Complete fresh same-SHA quality gate (`343 passed, 0 failed`) | **PASS** | `python3 scripts/quality_gate.py` on `a3829f60c2925d4e8d226a43bda7304f7061a2a4` |
| AC27 | SuperAgent, SSE reconnect, pipelines, RAG & business asset regressions | **PASS** | Full 343/343 backend regression suite PASS |
| AC28 | Authorized target server real-provider & mixed-load acceptance | **NOT RUN** | Pending authorized window (`docs/v2/knowledge-center-v2/server-acceptance.md`) |

## 3. Sanitized Browser Screenshots (`docs/v2/knowledge-center-v2/screenshots/`)
- `overview-desktop.png`
- `reader-three-pane.png`
- `reader-original-safe.png`
- `reader-responsive-1024.png`
- `responsive-header-390.png`
- `settings-summary-model.png`
