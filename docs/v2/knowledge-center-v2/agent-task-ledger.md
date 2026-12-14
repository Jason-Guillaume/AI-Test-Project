# Knowledge Center V2 Hardening — Agent Task Ledger

> **Lead Agent:** Master Coordinator (`feature/knowledge-center-v2-hardening`, base `5e7570cefdcc964145874b0c3cae795a8f9ffb5b`)

| Track | Sub-Agent | Requirements | Exclusive Ownership | Status | Notes |
|---|---|---|---|---|---|
| Lead | Lead Engineering Agent | Ancestry check, shared ORM/Alembic `harden_knowledge_summaries_idx`, `rq_worker.py`, shared schemas, OpenAPI/TS regeneration, final integration & full-SHA gate | `reader_models.py`, `alembic/versions/harden_knowledge_summaries_idx.py`, `rq_worker.py`, `schemas.py`, `openapi.json`, `schema.d.ts` | **DONE** | Candidate SHA `a3829f6`, `11/11` gate (`343/343` pytest) PASS |
| A | `kc-v2-evidence` | K01, K03, K08 | `summaries/visibility.py`, `summaries/extractor.py`, `summaries/validator.py`, `reader/evidence.py`, `scripts/repair_legacy_summaries.py`, `document_maintenance.py` soft-delete retire, `tests/knowledge/test_v2_evidence_lifecycle.py` | **DONE** | `16 passed`, Ruff 0 errors |
| B | `kc-v2-aggregation` | K02, K04 | `summaries/partitioner.py`, `summaries/engine.py`, `summaries/manifest.py`, `tests/knowledge/test_v2_coverage_aggregation.py` | **DONE** | `9 passed`, Ruff 0 errors |
| C | `kc-v2-runtime` | K05, K06 | `summaries/review.py`, `summaries/jobs.py`, `summaries/worker.py`, `tests/knowledge/test_v2_concurrency_runtime.py` | **DONE** | `10 passed` (dual PG sessions + barrier), Ruff 0 errors |
| D | `kc-v2-budget` | K07, K10 | `summaries/budget.py`, `summaries/model_binding.py`, `summaries/auto_scheduler.py`, `tests/knowledge/test_v2_budget_autosummary.py` | **DONE** | `10 passed`, Ruff 0 errors |
| E | `kc-v2-retrieval` | K09 | `retrieval_routing.py`, `integrations/handoff.py`, `agents/context/asset_queries.py`, `tests/knowledge/test_v2_hierarchical_retrieval.py` | **DONE** | `10 passed`, recall@5 1.00 vs 1.00, Import Linter 0 broken |
| F | `kc-v2-qa` | K11, K12 | `frontend/src/shared/layouts/PlatformLayout.tsx` + `index.css` (390px/320px fix), `frontend/src/domains/knowledge/*`, `backend/scripts/benchmark_knowledge_center.py`, `frontend/e2e/knowledge-center.spec.ts`, `docs/v2/knowledge-center-v2/*` | **DONE** | Chromium `1 passed` (0 errors, 0 overflow at 1440/1024/390/320px), benchmark PASS |
