# Migration and Rollback

## Schema Impact

- No `models.py` or `backend/alembic/versions/` file changed between baseline `5791b99` and the integrated candidate (`git diff --stat 5791b99..HEAD -- 'backend/**/models.py' backend/alembic` is empty).
- New fields such as Skill resource manifests, MCP tool policies (`timeout_seconds`), match preview digests and event envelope fields (`schema_version`, `sequence`, `attempt_id`, `turn_id`) are stored in existing JSON/JSONB columns or computed at read time.
- The quality gate step "Alembic 升降级与空库初始化" passes on the candidate (see `test-results.md`).

## API Compatibility

- Changes are additive. Old event fields (`id`, `worker_run_id`, `attempt_no`, `plan_version`, `trace_id`, `job_id`, `job_event_id`) are kept as aliases.
- Old list endpoints (`GET .../superagent/tasks?limit=`) remain; paged endpoints are new routes (`.../tasks/paged`, `.../conversations/paged`).
- Historical events and runs stay readable; no data rewrite was performed.

## Deployment Prerequisites

1. Back up the PostgreSQL database and report volumes per the existing deployment playbook.
2. Preserve encryption keys and environment configuration; this candidate adds no new required settings.
3. Update `frontend/nginx.conf` (in-image) and the external server Nginx. The SSE locations for `/superagent/(conversations/{id}/messages|tasks/{id}/events|tasks/{id}/chat)/stream` need `proxy_buffering off`, `gzip off` and `proxy_read_timeout` above the 15 s heartbeat (600 s used in-image).

## Rollback

- Code rollback: redeploy the previously approved image SHA. No migration downgrade is needed because the migration head is unchanged.
- Frontend rollback restores the previous Nginx config in the image. The external Nginx SSE block can stay, since it only disables buffering on the stream paths.
- Persisted events written by the candidate carry extra JSON keys that older code ignores.
