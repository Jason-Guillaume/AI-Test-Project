#!/usr/bin/env bash
# 只读健康与队列巡检脚本（绝不输出凭据或修改运行态）
set -euo pipefail

COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-atp-prod}"
COMPOSE_FILE="${COMPOSE_FILE:-deploy/compose.production.yml}"
ENV_FILE="${ENV_FILE:-}"
FRONTEND_PORT="${V2_FRONTEND_PORT:-5180}"

compose_cmd=(docker compose -p "${COMPOSE_PROJECT_NAME}" -f "${COMPOSE_FILE}")
if [[ -n "${ENV_FILE}" ]]; then
  compose_cmd+=(--env-file "${ENV_FILE}")
fi

echo "==> [1/4] 检查 Compose 服务与健康状态"
"${compose_cmd[@]}" ps

echo "==> [2/4] 检查前端回环入口 /healthz 与 /readyz"
curl -fsS --max-time 5 "http://127.0.0.1:${FRONTEND_PORT}/healthz" >/dev/null
echo "  /healthz: OK"
curl -fsS --max-time 5 "http://127.0.0.1:${FRONTEND_PORT}/readyz" >/dev/null
echo "  /readyz: READY"

echo "==> [3/4] 检查数据库 Alembic 版本与单 head 状态"
"${compose_cmd[@]}" exec -T backend python -m alembic current

echo "==> [4/4] 检查 Redis 调度主锁、RQ Worker 数量与队列深度"
"${compose_cmd[@]}" exec -T backend python - <<'PY'
import os
import redis

conn = redis.Redis.from_url(os.environ["REDIS_URL"], socket_timeout=3, socket_connect_timeout=2)
lock_ttl = conn.ttl("atp:scheduler:leader_lock")
workers = [k.decode() for k in conn.scan_iter(match="rq:worker:atp-rq-*") if conn.ttl(k) > 0 and not conn.hexists(k, "death")]
print(f"  scheduler_leader_lock_ttl={lock_ttl}s")
print(f"  active_rq_workers={len(workers)}")
for queue in ("atp_agent", "atp_pipeline", "atp_background", "atp_execution"):
    print(f"  queue[{queue}]={conn.llen(f'rq:queue:{queue}')}")
if lock_ttl <= 0 or not workers:
    raise SystemExit("巡检异常：调度主锁失效或无活跃 RQ Worker")
PY

echo "只读健康巡检通过。"
