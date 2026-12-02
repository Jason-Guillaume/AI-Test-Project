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
PIPELINE_GIT_CACHE_ROOT=/data/storage/git-cache
PIPELINE_VENV_CACHE_ROOT=/data/storage/venv-cache

# 定时调度与报告分享默认策略
DEFAULT_SCHEDULE_TIMEZONE=Asia/Shanghai
DEFAULT_REPORT_SHARE_TTL_HOURS=168
ALLURE_RETENTION_DAYS=30
ALLURE_KEEP_LATEST_VERSIONS=20
```

---

## 2. 既有域名与 Nginx 反向代理参考（不新建外部 CI 或 OSS）

复用平台现有 HTTPS 站点配置，只需确保 `/api/v1/public/reports/` 与 `/api/v1/projects/` 代理至后端 FastAPI 服务，并透传响应安全头：

```nginx
location /api/v1/public/reports/ {
    proxy_pass http://atp_v2_backend:8001;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    # Allure 报告包含静态 JSON/JS/附件，禁止缓冲超时过短
    proxy_read_timeout 60s;
}
```

- **报告源隔离建议**：若希望防止 Allure 静态 HTML 与主站共享会话 Cookie，可将 `PUBLIC_REPORT_BASE_URL` 指向既有主域下的独立子域（如 `reports.<your-domain>`），并在该虚拟主机中仅放行 `/api/v1/public/reports/` 路径。
- **共享存储要求**：API、RQ Worker 与（如需要）清理任务必须挂载同一持久化产物卷（`/data/storage`），确保 Worker 原子发布的不可变 Allure 目录可被 API 进程直接托管。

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
