FROM python:3.12-slim-bookworm

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG ALLURE_VERSION=2.32.2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ALLURE_CLI_PATH=/opt/allure/bin/allure \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# 安装受控本地执行所需的最小系统工具（Git CLI、OpenSSH 客户端、Java 17 运行时与固定版本 Allure 2 CLI）
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    openssh-client \
    ca-certificates \
    curl \
    openjdk-17-jre-headless \
    && curl -fsSL "https://github.com/allure-framework/allure2/releases/download/${ALLURE_VERSION}/allure-${ALLURE_VERSION}.tgz" -o /tmp/allure.tgz \
    && mkdir -p /opt/allure \
    && tar -xzf /tmp/allure.tgz --strip-components=1 -C /opt/allure \
    && ln -sf /opt/allure/bin/allure /usr/local/bin/allure \
    && rm -f /tmp/allure.tgz \
    && rm -rf /var/lib/apt/lists/*

# 创建独立低权限业务用户，禁止以 root 运行普通任务
RUN groupadd --gid 10001 atp && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash atp

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 -i "${PIP_INDEX_URL}" -r requirements.txt \
    && playwright install --with-deps chromium \
    && chmod -R a+rX "${PLAYWRIGHT_BROWSERS_PATH}" \
    && rm -rf /var/lib/apt/lists/*

COPY . .
COPY docker-entrypoint.sh /usr/local/bin/testplatform-entrypoint
RUN chmod +x /usr/local/bin/testplatform-entrypoint \
    && mkdir -p /data/storage /data/allure-reports /data/workspaces \
    && chown -R atp:atp /app /data

USER atp

EXPOSE 8001
ENTRYPOINT ["/usr/local/bin/testplatform-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
