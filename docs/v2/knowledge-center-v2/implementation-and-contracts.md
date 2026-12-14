# Knowledge Center V2 Hardening — Shared Contracts & Architecture

> **Branch:** `feature/knowledge-center-v2-hardening`  
> **Base:** `feature/knowledge-center @ 5e7570cefdcc964145874b0c3cae795a8f9ffb5b`  
> **Required Ancestor:** `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f` (verified via `git merge-base --is-ancestor`)  
> **Alembic Head:** `harden_knowledge_summaries_idx` (30 chars <= 32, additive only, 0 new tables, 103 tables preserved)

## 1. Frozen Shared Contracts

### 1.1 Canonical Evidence Identity (K01)
- Format: `ev2:<sha256[:32]>` (36 chars <= 64 schema max)
- Hash input tuple (canonical JSON, UTF-8, sorted):
  `(project_id, document_id, document_version, content_hash, projection_revision, section_id, block_id, "unicode_codepoint_v1", start_offset, end_offset, excerpt_hash)`
- Coordinate system: **block-relative Unicode code points** (`unicode_codepoint_v1`) against `section.blocks_json[block_id].text`.
- Merge rule: identical canonical ID + identical anchor deduplicates; same ID + different anchor **fails closed** (`EvidenceCollisionError`). All child references (`source_facts`, `source_rules`, `source_constraints`, `terms`, `stated_flows`, `test_suggestions`, `abstract_clauses`, `conflicts`) are remapped atomically.

### 1.2 Source Lifecycle Visibility Predicate (K03)
- Shared helper `backend/app/modules/knowledge/summaries/visibility.py`:
  - `is_summary_source_visible(db, summary, project_id)` & `filter_visible_summaries(db, project_id, summaries)`
  - Verifies active non-deleted `KnowledgeDocument` and `KnowledgeBase` for single-doc/section scopes, and verifies **every** member document in `source_manifest_json` for `topic`/`base` aggregates. Mixed-source aggregates containing any deleted/moved document are excluded from normal read surfaces (`list_summaries`, `overview`, `reader`, `compare`, `handoff`, `retrieval`).
  - On soft-delete: in the same transaction set `is_current=False`, `generation_status='stale'`, `stale_reason='来源文档已删除'` on affected doc/section summaries and dependent aggregates.

### 1.3 Claim-Level Grounding & Verification States (K08)
- Column `knowledge_summaries.verification_status`:
  - `unverified` | `structurally_valid` | `grounding_checked` | `human_approved` | `ambiguous_legacy`
- `SummaryPayload` additive v2 fields (backward-compatible with v1 `abstract`):
  - `abstract_clauses: list[CitedFactItem]` (legacy `abstract` rendered as projection of cited clauses)
  - `conflicts: list[ConflictItem]` (`statement_a`, `evidence_ids_a`, `statement_b`, `evidence_ids_b`, `note`)
  - `verification_status: str`
  - `grounding_checks: dict` (deterministic checks: anchor hash/range match, numeric/unit/negation preservation, exact quote check)

### 1.4 Full Partition Coverage & Full-Scope Aggregation (K02, K04)
- No 24,000-char prefix cutoff: `partitioner.py` traverses 100% of blocks in order, subdivides oversized single blocks on safe boundaries with exact block-relative coordinates, accounts for prompt + metadata + output reserve.
- Coverage contract (`CoverageInfo`): `total_units`, `processed_units`, `failed_units_count`, `skipped_units`, `pending_units`, `source_chars_total`, `source_chars_processed`, `is_partial`, `fallback_mode`, `limitations` (plus legacy `processed`/`total`/`failed_units` aliases).
- Full-scope vs batch cap (K04): `total_authorized` (full KB/topic denominator, e.g. 305) is strictly separate from `batch_size` (<= 20), `completed`, `partial`, `failed`, `remaining`, `continuation_available`, and `scope_mode` (`full_scope` | `explicit_subset`).

### 1.5 Atomic Revisions, Review Locking & Fenced Publication (K05, K06)
- Partial unique index `uq_ksum_one_current_per_scope` on `(project_id, scope_type, scope_key) WHERE is_current IS TRUE`.
- `review_summary`: atomic conditional SQL `UPDATE knowledge_summaries SET review_status=..., review_revision=review_revision+1 ... WHERE id=... AND project_id=... AND review_revision=:expected AND generation_status IN ('ready','partial') RETURNING ...` — 0 rows affected raises `409 SUMMARY_REVIEW_CONFLICT`. Audit written in same transaction.
- `allocate_next_revision`: PostgreSQL advisory transaction lock (`pg_advisory_xact_lock`) keyed on `(project_id, scope_type, scope_key)` prevents concurrent revision collisions.
- `worker.py`: partition checkpoints persisted in `Job.result_summary["checkpoints"]`; publication acquires same scope advisory lock, verifies active job ownership/claim/cancellation + live source/membership hash, and atomically flips `is_current` in one short transaction.
- `rq_worker.py`: explicitly registers `app.modules.knowledge.summaries.worker`.
- Idempotency key enforces request fingerprint match (`409 IDEMPOTENCY_CONFLICT` if same key reused for different scope/model).

### 1.6 Centralized Budget Enforcement & Auto-Summarize Lifecycle (K07, K10)
- `budget.py`: atomic reservation/reconciliation for `max_input_tokens`, `max_output_tokens`, `max_calls`, `max_total_tokens`, `max_cost_usd` (if pricing known, else `cost_known=False`), wall-clock timeout, bounded retry with exponential backoff + `Retry-After` on transient errors (429/5xx/timeout) only; permanent validation/config/auth errors never auto-retried; `allow_extractive_fallback=False` strictly honored everywhere.
- `auto_scheduler.py`: after-commit idempotent scheduling hook invoked after successful parse/projection when `kb.summary_config_json.get("auto_summarize")` is True. Never runs network calls in DB transactions; never triggers on pure reindex or failed parse; never triggers mass backfill on enabling setting.

### 1.7 Hierarchical Retrieval & Server-Side Handoff Verification (K09)
- `retrieval_routing.py`: opt-in (`use_summary_routing: bool = False` default) summary routing hint stage over visible, current, trusted (`approved` or explicitly allowed `grounding_checked`/`structurally_valid`) summaries; provides boost/candidate expansion while retaining full raw hybrid RAG fallback; raw citations remain the sole factual authority; trace metadata recorded separately (`summary_routing_trace`).
- `handoff.py`: server-side resolution of `excerpt_anchor` from canonical block coordinates + `excerpt_hash` (rejects tampered `excerpt_text` mismatch); re-validates scope/visibility/version at preview and execution.
