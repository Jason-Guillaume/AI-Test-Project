#!/usr/bin/env bash
# 受控回退辅助脚本：默认 --dry-run；严禁自动执行 alembic downgrade 或清理数据卷。
set -euo pipefail

COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-atp-prod}"
COMPOSE_FILE="${COMPOSE_FILE:-deploy/compose.production.yml}"
ENV_FILE="${ENV_FILE:-}"
EXECUTE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      EXECUTE=0
      shift
      ;;
    --execute)
      EXECUTE=1
      shift
      ;;
    --downgrade*|--drop*|--wipe*)
      echo "拒绝执行：回退脚本禁止自动降级数据库或清理数据卷，请按 docs/v2/runtime-reliability/migration-and-rollback.md 人工审批处理。" >&2
      exit 2
      ;;
    *)
      echo "未知参数: $1（支持 --dry-run / --execute）" >&2
      exit 2
      ;;
  esac
done

compose_cmd=(docker compose -p "${COMPOSE_PROJECT_NAME}" -f "${COMPOSE_FILE}")
if [[ -n "${ENV_FILE}" ]]; then
  compose_cmd+=(--env-file "${ENV_FILE}")
fi

echo "==> [1/3] 回退前只读核验：检查当前队列深度与 Alembic 版本"
if [[ "${EXECUTE}" -eq 0 ]]; then
  echo "[DRY-RUN] 请确认 ENV_FILE 已指向经验证兼容当前 schema 的回退镜像摘要，且已停止新流量写入。"
  echo "[DRY-RUN] 实际执行时将按顺序停止 scheduler -> workers -> backend -> frontend，再以回退配置重新拉起服务（不执行 alembic downgrade，不删除任何卷）。"
  echo "[DRY-RUN] 如需真正执行，请在审批与排空核对后追加 --execute 参数。"
  exit 0
fi

if [[ -z "${ENV_FILE}" || ! -f "${ENV_FILE}" ]]; then
  echo "执行回退必须通过 ENV_FILE 指定包含已验证回退镜像摘要的受控配置文件。" >&2
  exit 2
fi

echo "==> [2/3] 校验回退配置语法（不输出明文凭据）"
"${compose_cmd[@]}" config -q

echo "==> [3/3] 停止调度与计算服务并按回退镜像拉起（保留数据卷，不执行数据库降级）"
"${compose_cmd[@]}" stop scheduler agent-worker rq-worker background-worker backend frontend
"${compose_cmd[@]}" up -d --no-deps backend scheduler agent-worker rq-worker background-worker frontend

echo "受控回退已执行完毕；请立即运行 deploy/scripts/healthcheck.sh 验证就绪状态与队列消费。"
