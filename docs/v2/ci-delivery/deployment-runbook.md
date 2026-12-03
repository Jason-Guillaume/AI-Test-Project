# 定时 CI 流水线与在线 Allure 报告部署与回退手册

> **适用范围**：复用现有平台域名、Nginx TLS 反向代理、PostgreSQL 16、Redis 7 与持久化卷的生产/测试服务器部署。  
> **安全声明**：以下均为占位符与配置契约，真实凭据仅允许存放在服务器受控密钥管理中，严禁提交至 Git 仓库。

---

## 1. 环境变量配置契约（复用既有键名，不新增冲突配置）

```dotenv
# 平台外部访问基准 URL（用于飞书卡片与运行详情链接，严禁使用 localhost 或私网 IP）
PUBLIC_APP_BASE_URL=https://<your-existing-platform-domain>

# 可选：独立报告子域（推荐在既有主域下隔离 Cookie 作用域，留空则复用 PUBLIC_APP_BASE_URL）
PUBLIC_REPORT_BASE_URL=https://<optional-reports-subdomain>

# Runner 镜像内固定 Allure 2 CLI 路径（Dockerfile 默认值）
ALLURE_CLI_PATH=/opt/allure/bin/allure

# 允许拉取的远端 Git 主机白名单
ALLOWED_GIT_HOSTS=codeup.aliyun.com

# 授权本地工作区与受控缓存根目录（需挂载至 API / RQ Worker 共享持久化存储）
LOCAL_WORKSPACE_ALLOWED_ROOTS=/data/workspaces
ARTIFACT_STORAGE_DIR=/data/storage
PIPELINE_GIT_CACHE_ROOT=/data/storage/git-cache
PIPELINE_VENV_CACHE_ROOT=/data/storage/venv-cache

# 独立 Allure 报告根目录与受控静态卸载/缓存开关（严禁与通用 storage 卷混挂给 Nginx）
ALLURE_REPORT_ROOT=/data/allure-reports
ALLURE_STATIC_OFFLOAD_ENABLED=true
ALLURE_INTERNAL_REDIRECT_PREFIX=/_internal_allure
ALLURE_AUTH_CACHE_ENABLED=true
ALLURE_AUTH_CACHE_TTL_SECONDS=45
ALLURE_PRECOMPRESS_GZIP_SIDECARS=true

# 定时调度与报告分享默认策略
DEFAULT_SCHEDULE_TIMEZONE=Asia/Shanghai
DEFAULT_REPORT_SHARE_TTL_HOURS=168
ALLURE_RETENTION_DAYS=30
ALLURE_KEEP_LATEST_VERSIONS=20
```

---

## 2. 既有域名与 Nginx 反向代理参考（含 Gzip、HTTP/2、日志脱敏与 `X-Accel-Redirect` 卸载）

复用平台现有 HTTPS 站点配置，确保只读挂载独立报告卷（`/srv/allure-readonly:ro`，**绝不挂载 `/data/storage`**），启用压缩、上游连接复用与日志脱敏，并保留所有非报告路由超时与 SSE 关闭缓冲策略：

```nginx
upstream atp_backend {
    server atp_v2_backend:8001;
    keepalive 32;
    keepalive_requests 1000;
    keepalive_timeout 60s;
}

# 脱敏公开报告分享令牌（避免访问日志与 Referer 泄露 bearer token）
map $request_uri $atp_redacted_uri {
    ~^(/api/v1/public/reports/)[^/?]+(.*)$ $1[REDACTED]$2;
    ~^(/public/reports/)[^/?]+(.*)$ $1[REDACTED]$2;
    default $request_uri;
}
map $http_referer $atp_redacted_referer {
    ~^(https?://[^/]+)?(/api/v1/public/reports/)[^/?]+(.*)$ $1$2[REDACTED]$3;
    ~^(https?://[^/]+)?(/public/reports/)[^/?]+(.*)$ $1$2[REDACTED]$3;
    default $http_referer;
}
log_format atp_redacted '$remote_addr - $remote_user [$time_local] '
                        '"$request_method $atp_redacted_uri $server_protocol" '
                        '$status $body_bytes_sent "$atp_redacted_referer" "$http_user_agent"';

server {
    # 边缘 HTTPS / HTTP/2：Nginx >= 1.25.1 使用下两行；旧版 Nginx 使用 `listen 443 ssl http2;`
    listen 443 ssl;
    http2 on;
    access_log /var/log/nginx/access.log atp_redacted;

    gzip on;
    gzip_comp_level 4;
    gzip_min_length 1024;
    gzip_vary on;
    gzip_proxied any;
    gzip_types text/plain text/css text/xml text/javascript application/javascript application/json application/xml image/svg+xml;

    location ^~ /_internal_allure/ {
        internal;
        alias /srv/allure-readonly/;
        sendfile on;
        tcp_nopush on;
        etag on;
        gzip on;
        gzip_static on;
        add_header X-Content-Type-Options "nosniff" always;
        add_header Referrer-Policy "no-referrer" always;
        add_header Content-Security-Policy "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; object-src 'none'; frame-ancestors 'self';" always;
    }

    location /api/v1/public/reports/ {
        proxy_pass http://atp_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 60s;
    }
}
```

- **报告源隔离建议**：若希望防止 Allure 静态 HTML 与主站共享会话 Cookie，可将 `PUBLIC_REPORT_BASE_URL` 指向既有主域下的独立子域（如 `reports.<your-domain>`），并在该虚拟主机中仅放行 `/api/v1/public/reports/` 与内部 `/_internal_allure/`。
- **共享存储要求**：API、RQ Worker 与 Scheduler 共同读写挂载 `atp_v2_allure_reports:/data/allure-reports`（以及通用产物卷 `atp_v2_storage:/data/storage`）；Nginx **仅以只读 `:ro` 挂载 `atp_v2_allure_reports:/srv/allure-readonly`**。历史位于 `/data/storage/project_*/allure*` 的旧报告由 FastAPI 自动识别并走授权 `FileResponse` 回退，无需迁移或暴露通用卷。
- **灰度与秒级回退**：部署时推荐先关闭卸载与缓存验证 P1 压缩，再逐项开启 `ALLURE_STATIC_OFFLOAD_ENABLED=true` 与 `ALLURE_AUTH_CACHE_ENABLED=true`；出现异常时可随时设回 `false` 即刻退回纯授权 `FileResponse` 与直连 DB 校验（详见 [docs/v2/report-performance/rollback.md](../report-performance/rollback.md)）。

---

## 3. 升级部署步骤

1. **备份**：备份 PostgreSQL 数据库、现有 `.env` 与 `/data/storage` 元数据。
2. **构建镜像**：使用更新后的 `backend/Dockerfile` 构建包含 OpenJDK 17 + 固定版本 Allure 2 CLI（`2.32.2`）的镜像，低权限用户 `atp` 运行。
3. **执行迁移**：在后端容器内运行 `alembic upgrade head`（升级至 `add_scheduled_ci_delivery`）。
4. **启动服务**：确保仅启动必要进程组合：API 服务、RQ Worker、`python -m app.workers.scheduler_entry`（支持多实例热备，由 Redis 分布式锁选举唯一主调度节点）。
5. **启动预检**：调用 `GET /api/v1/projects/{project_id}/pipelines/runner-preflight`，确认 `ready: true`。

---

## 4. 安全回退预案

1. **止血**：在流水线工作台关闭 `schedule_enabled` 开关并暂停新通知投递；对运行中的任务通过取消接口优雅排空。
2. **应用回退**：切回上一版本 API / Worker / Scheduler 镜像与 Nginx 配置，**严禁删除 `/data/storage` 中已归档的 Allure 报告目录**。
3. **数据库回退（仅当确认需要降级 Schema 时）**：在完整备份前提下执行 `alembic downgrade add_superagent_workspace_tables`；若仅回退应用代码，新列均为兼容扩展，可先保留表结构避免数据丢失。
