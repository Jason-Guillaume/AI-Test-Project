#!/usr/bin/env bash
# AI-Test-Project V2 一键并行构建与部署脚本（启用 BuildKit + 复用重型 Runner 基础镜像）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/docker-compose.v2.yml}"
RUNNER_BASE_IMAGE="${RUNNER_BASE_IMAGE:-atp-runner-base:v1}"
PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.org/simple}"

export DOCKER_BUILDKIT=1
export COMPOSE_DOCKER_CLI_BUILD=1

cd "${REPO_ROOT}"

# 1. 若重型测试执行器基础镜像不存在（或显式指定 REBUILD_RUNNER_BASE=1），则构建并缓存
if [[ "${REBUILD_RUNNER_BASE:-0}" == "1" ]] || ! docker image inspect "${RUNNER_BASE_IMAGE}" >/dev/null 2>&1; then
  echo "[deploy] 构建重型基础镜像 ${RUNNER_BASE_IMAGE} ..."
  docker build \
    --build-arg "PIP_INDEX_URL=${PIP_INDEX_URL}" \
    -f "${REPO_ROOT}/backend/Dockerfile.runner-base" \
    -t "${RUNNER_BASE_IMAGE}" \
    "${REPO_ROOT}/backend"
else
  echo "[deploy] 复用已存在的基础镜像 ${RUNNER_BASE_IMAGE}"
fi

# 2. 并行构建后端（api / worker）与前端镜像
echo "[deploy] 并行构建全部服务镜像（docker compose build --parallel）..."
docker compose -f "${COMPOSE_FILE}" build --parallel "$@"

# 3. 启动或滚动更新服务（传 --build-only 时仅构建不启动）
if [[ "${BUILD_ONLY:-0}" == "1" ]]; then
  echo "[deploy] BUILD_ONLY=1，跳过 docker compose up"
  exit 0
fi

echo "[deploy] 启动服务栈（docker compose up -d）..."
docker compose -f "${COMPOSE_FILE}" up -d
echo "[deploy] 完成。可通过 docker compose -f ${COMPOSE_FILE} ps 查看状态。"
