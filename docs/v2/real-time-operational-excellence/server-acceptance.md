# Server Acceptance

No server, staging project, or configured provider endpoint was available to this verification run. Every server-side scenario is therefore **BLOCKED** or **NOT TESTED**. None of them may be passed using `FunctionModel`, `TestModel`, or screenshots.

## Deployed Baseline (to record before rollout)

| Field | Value |
| :--- | :--- |
| Deployed SHA | NOT RECORDED (no server access) |
| Image IDs | NOT RECORDED |
| Migration head | NOT RECORDED (candidate head is unchanged from `5791b99`) |
| Domain | NOT RECORDED |

## Scenario Status

| ID | Scenario | Status | Needed to unblock |
| :--- | :--- | :--- | :--- |
| A-01 | Real streaming provider: timestamps at provider, origin, public HTTPS and browser; multiple deltas; p95 event-to-render ≤ 1 s | BLOCKED | Authorized model endpoint, server access, authenticated SSE client |
| A-01 | Non-streaming provider labeled correctly | BLOCKED | Provider without streaming support |
| A-02 | Real MCP server and Skill execution with live tool events | BLOCKED | Authorized MCP server in staging |
| A-03 | Read-only counting without task creation against a real model | BLOCKED | Real model with tool calling |
| A-05 | Lease renewal and heartbeat through both Nginx layers during long silent tools | BLOCKED | External Nginx config (not in repository) |
| R-01 | Scheduled pipelines, Codeup, online Allure, notification policy | NOT TESTED | Staging environment |
| — | External Nginx SSE buffering/compression/read timeout | BLOCKED | Server config access; in-image `frontend/nginx.conf` is updated |

## Procedure When Access Is Granted

1. Record the table above; back up DB and report volumes.
2. Deploy the candidate to staging only; build sequentially on constrained hosts and watch scheduler/worker memory.
3. Measure SSE against the origin and through each Nginx layer with an authenticated client, recording first-delta and heartbeat timestamps.
4. Run A-01 to A-05 and B-01 to B-04 in a real browser; record pass/fail/blocked in `test-results.md`.
5. Stop and roll back on P0 security issues, incorrect data mutation, replay duplicates, broken streaming, or regression.
