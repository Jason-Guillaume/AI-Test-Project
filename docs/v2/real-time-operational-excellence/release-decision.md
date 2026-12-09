# Release Decision

- **Integrated branch**: `feature/v2-realtime-operational-excellence`
- **Integrated SHA**: the commit that adds this file (parent `d4f8445`)
- **Baseline**: `5791b99`

## Verdict

| Decision | Verdict |
| :--- | :--- |
| Local readiness | **Candidate ready for review.** All 10 quality gate steps pass, the full backend run gives 211 passed, and the frontend build succeeds. |
| Server readiness | **Not decided. Blocked.** No staging server, provider endpoint, or external Nginx access was available (`server-acceptance.md`). |
| Production deployment / merge to `main` | **Not approved.** Needs explicit owner approval after server acceptance. |

## Open Risks

1. Real provider streaming, TTFT and p95 render latency are unmeasured (A-01).
2. External Nginx SSE configuration is unverified. Only the in-image `frontend/nginx.conf` is updated.
3. No real-browser journeys or screenshots exist yet. UI behavior is verified only by typecheck, lint, unit tests and build.
4. Large workloads (300 APIs, 2,000 cases, 2,000 import rows) have no measured timings.
5. The pipeline run list (`limit=50`) still uses client pagination; see `implementation.md` §4.
6. The latest full gate run had four timeout failures under host overload. They pass on re-run; a clean full run on an idle host is still recommended before rollout.

## Required Before Rollout

1. Owner reviews the deferrals in `implementation.md` §4.
2. Run the browser journeys and record the results and screenshots.
3. Run server acceptance per `server-acceptance.md`, then make the release decision again.
