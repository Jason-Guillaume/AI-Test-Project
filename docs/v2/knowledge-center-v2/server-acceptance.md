# Knowledge Center V2 Hardening — Authorized Server Acceptance Checklist

> **Status:** `PENDING / NOT RUN` (superseded by consolidated checklist in `docs/v2/knowledge-center-production-integration/server-acceptance.md`)  
> **Scope:** Integrates Runtime Reliability (`dbaf70d`) + Knowledge Center V1 (`5e7570c`) + Knowledge Center V2 Hardening (`a3829f60c2925d4e8d226a43bda7304f7061a2a4`; errata: earlier draft cited `1a65efe`)

| ID | Check Category | Verification Procedure | Status |
|---|---|---|---|
| SA-01 | Host & Deployment Profile | Inspect actual CPU/RAM/disk/container limits, DB pool & Redis capacity; pin candidate SHA on isolated staging host | **NOT RUN** |
| SA-02 | Backup & Restore | Full `pg_dump`, restore to disposable DB, verify 103 tables and legacy RAG row/fingerprint counts | **NOT RUN** |
| SA-03 | Additive Migration & Dry-Run Repair | Execute `alembic upgrade head` (`harden_knowledge_summaries_idx`) and `repair_legacy_summaries.py --dry-run` | **NOT RUN** |
| SA-04 | Clean RQ Worker Bootstrap | Start standalone `python -m app.workers.rq_worker`; verify `knowledge_summary` registered on `atp_background` without API imports | **NOT RUN** |
| SA-05 | Hard-Kill Worker Recovery | Kill RQ worker mid-partition after checkpoint save; verify recovery skips completed partitions without duplicate publication | **NOT RUN** |
| SA-06 | Redis Transient Failure | Inject brief Redis outage; verify `QueueState.UNKNOWN` preserves ownership without falsely cancelling active jobs | **NOT RUN** |
| SA-07 | Real Authorized Chat Provider | Configure approved Chat model & hard budget cap; run representative non-sensitive PRD/API/defect fixtures; human review citations | **NOT RUN** |
| SA-08 | Mixed-Load Lane Isolation | Run concurrent SuperAgent turns + 2,000-case automation pipeline + document indexing + summary backfill; compare latency vs host baseline | **NOT RUN** |
| SA-09 | TLS / SSE Reverse Proxy | Verify SuperAgent SSE streaming, reconnect replay, and Knowledge Center job status behind target reverse proxy | **NOT RUN** |
| SA-10 | Cross-Browser Matrix | Run Playwright Chromium, Firefox, and WebKit E2E journeys against staging URL | **NOT RUN** |
| SA-11 | Rollback Rehearsal | Disable `auto_summarize` & `use_summary_routing`, verify original reader and RAG search continue unimpaired | **NOT RUN** |
