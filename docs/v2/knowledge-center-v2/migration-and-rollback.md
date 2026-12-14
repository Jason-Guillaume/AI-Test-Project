# Knowledge Center V2 Hardening — Migration, Legacy Repair & Rollback Runbook

> **Alembic Head:** `harden_knowledge_summaries_idx` (30 chars <= 32)  
> **Parent Revision:** `add_knowledge_center_tables` (down_revision chain verified single-head)  
> **Table Count Impact:** 0 new tables (103 physical tables preserved; 100% ORM match)

## 1. Schema Changes
1. **Pre-index Safe Deduplication**: retires any duplicate `is_current=TRUE` rows per `(project_id, scope_type, scope_key)` keeping the highest `revision_number` (history preserved, zero deletes).
2. **Column**: `knowledge_summaries.verification_status VARCHAR(32) NOT NULL DEFAULT 'unverified'` + index `ix_knowledge_summaries_verification_status`.
3. **Partial Unique Index**: `uq_ksum_one_current_per_scope` ON `knowledge_summaries (project_id, scope_type, scope_key) WHERE is_current IS TRUE`.

## 2. Legacy Ambiguous Citation Remediation (Dry-Run First)
Before enabling summary reuse on environments with V1 summaries, run the restartable, zero-LLM repair script:

```bash
# 1. Dry-run audit (read-only, zero mutations, zero LLM calls)
cd backend && .venv/bin/python scripts/repair_legacy_summaries.py --dry-run

# 2. Apply safe invalidation (marks ambiguous legacy rows stale + is_current=False + ambiguous_legacy)
cd backend && .venv/bin/python scripts/repair_legacy_summaries.py --apply
```

Sample dry-run output on clean test DB:
```json
{"dry_run": true, "scanned": 0, "ambiguous_detected": 0, "updated": 0, "skipped_already_repaired": 0, "affected_ids": [], "details": []}
```

## 3. Safe Rollout & Rollback
1. Back up PostgreSQL and verify restore on a disposable clone before upgrading production.
2. Run `alembic upgrade head` (lock-time minimal: 1 column with constant default + 2 indexes on `knowledge_summaries`).
3. Keep `auto_summarize=false` and `use_summary_routing=false` by default until authorized pilot completes.
4. **Rollback**: disable summary generation (`auto_summarize=false`) or revert application image compatible with the additive schema. **Never auto-downgrade or drop tables in production.** Disposable downgrade/re-upgrade (`harden_knowledge_summaries_idx` -> `add_knowledge_center_tables` -> `pipeline_attempt_history` -> `head`) is verified passing in `tests/knowledge/test_migration_compat.py` and `tests/test_alembic_revisions_and_upgrade.py`.
