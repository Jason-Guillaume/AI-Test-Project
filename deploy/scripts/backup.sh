#!/usr/bin/env bash
# 单机生产备份脚本：在同一时间点备份 PostgreSQL（pg_dump -Fc）、版本清单与 SHA256 校验和。
# 禁止将密钥文件或明文凭据写入备份目录。
set -euo pipefail

COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-atp-prod}"
COMPOSE_FILE="${COMPOSE_FILE:-deploy/compose.production.yml}"
ENV_FILE="${ENV_FILE:-}"
BACKUP_ROOT="${BACKUP_ROOT:-./backups}"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --output-dir)
      BACKUP_ROOT="$2"
      shift 2
      ;;
    *)
      echo "未知参数: $1（支持 --dry-run / --output-dir <dir>）" >&2
      exit 2
      ;;
  esac
done

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_DIR="${BACKUP_ROOT}/${COMPOSE_PROJECT_NAME}-${TIMESTAMP}"

compose_cmd=(docker compose -p "${COMPOSE_PROJECT_NAME}" -f "${COMPOSE_FILE}")
if [[ -n "${ENV_FILE}" ]]; then
  compose_cmd+=(--env-file "${ENV_FILE}")
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[DRY-RUN] 将创建备份目录: ${TARGET_DIR}"
  echo "[DRY-RUN] 将记录镜像摘要、Alembic revision、执行 pg_dump -Fc 并计算 SHA256SUMS"
  echo "[DRY-RUN] 提示：生产切换前请另行备份持久化数据卷（pgdata / redisdata / storage / allure-reports / workspaces）并执行独立空库 pg_restore 演练。"
  exit 0
fi

umask 077
mkdir -p "${TARGET_DIR}"

echo "==> [1/4] 记录当前镜像与 Alembic revision"
"${compose_cmd[@]}" images > "${TARGET_DIR}/images.txt"
"${compose_cmd[@]}" exec -T backend python -m alembic current > "${TARGET_DIR}/alembic-revision.txt"

echo "==> [2/4] 执行 PostgreSQL 逻辑备份（pg_dump -Fc）"
"${compose_cmd[@]}" exec -T postgres pg_dump -U atp_v2 -d testplatform_v2 -Fc > "${TARGET_DIR}/postgres.dump"

echo "==> [3/4] 触发 Redis 持久化落盘（BGSAVE）并记录卷名清单"
"${compose_cmd[@]}" exec -T redis redis-cli BGSAVE >/dev/null || true
docker volume ls --filter "label=com.docker.compose.project=${COMPOSE_PROJECT_NAME}" --format '{{.Name}}' > "${TARGET_DIR}/volumes.txt"

echo "==> [4/4] 生成 SHA256 校验和"
(
  cd "${TARGET_DIR}"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum images.txt alembic-revision.txt postgres.dump volumes.txt > SHA256SUMS
  else
    shasum -a 256 images.txt alembic-revision.txt postgres.dump volumes.txt > SHA256SUMS
  fi
)

echo "备份完成：${TARGET_DIR}（请在独立空库执行 pg_restore --exit-on-error --no-owner 校验恢复有效性）。"
