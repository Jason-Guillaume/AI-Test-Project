# BuildKit 需启用 DOCKER_BUILDKIT=1（Docker 20.10+ 内置支持 RUN --mount=type=cache，无需远程拉取 syntax 镜像）

ARG RUNNER_BASE_IMAGE=atp-runner-base:v1

# --- Stage 1: 轻量公共核心依赖（无 OpenJDK / Allure / Chromium） ---
FROM python:3.12-slim-bookworm AS base

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 atp && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash atp

WORKDIR /app

COPY requirements-core.txt ./requirements-core.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --default-timeout=120 --retries=5 -i "${PIP_INDEX_URL}" -r requirements-core.txt

# --- Stage 2: API / Scheduler 轻量生产镜像 ---
FROM base AS api

COPY --chown=atp:atp . .
COPY docker-entrypoint.sh /usr/local/bin/testplatform-entrypoint
RUN chmod +x /usr/local/bin/testplatform-entrypoint \
    && mkdir -p /data/storage /data/allure-reports /data/workspaces \
    && chown -R atp:atp /data

USER atp

EXPOSE 8001
ENTRYPOINT ["/usr/local/bin/testplatform-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]

# --- Stage 3: RQ Worker 测试执行器镜像（复用预构建重型基础镜像） ---
FROM ${RUNNER_BASE_IMAGE} AS worker

ARG PIP_INDEX_URL=https://pypi.org/simple

WORKDIR /app

COPY requirements-core.txt requirements-runner.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --default-timeout=120 --retries=5 -i "${PIP_INDEX_URL}" \
    -r requirements-core.txt -r requirements-runner.txt

COPY --chown=atp:atp . .
COPY docker-entrypoint.sh /usr/local/bin/testplatform-entrypoint
RUN chmod +x /usr/local/bin/testplatform-entrypoint \
    && mkdir -p /data/storage /data/allure-reports /data/workspaces \
    && chown -R atp:atp /data

USER atp

EXPOSE 8001
ENTRYPOINT ["/usr/local/bin/testplatform-entrypoint"]
CMD ["python", "-m", "app.workers.rq_worker"]
