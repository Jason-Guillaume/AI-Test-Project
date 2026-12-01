FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# 安装受控本地执行所需的最小系统工具（Git CLI 与基础运行时库）
RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 创建独立低权限业务用户，禁止以 root 运行普通任务
RUN groupadd --gid 10001 atp && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash atp

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 -i "${PIP_INDEX_URL}" -r requirements.txt

COPY . .
COPY docker-entrypoint.sh /usr/local/bin/testplatform-entrypoint
RUN chmod +x /usr/local/bin/testplatform-entrypoint \
    && mkdir -p /data/storage /data/workspaces \
    && chown -R atp:atp /app /data

USER atp

EXPOSE 8001
ENTRYPOINT ["/usr/local/bin/testplatform-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
