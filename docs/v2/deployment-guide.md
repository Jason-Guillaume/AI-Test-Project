# AI-Test-Project V2 部署与运维指南

## 1. 环境要求

- Docker 24+ 与 Docker Compose v2
- 本地开发（可选）：Python 3.12+、Node.js 20+
- **重要隔离原则**：V2 使用独立数据库 `testplatform_v2` 与独立端口（`5433` / `6380` / `8010` / `5180`），严禁将 V2 指向旧系统数据库 `testplatform_dev`。

## 2. 一键启动（Docker Compose）

```sh
# 1. 克隆并切换到 V2 重构分支
git clone https://github.com/Jason-Guillaume/AI-Test-Project.git
cd AI-Test-Project
git checkout rebuild/v2

# 2. 构建并启动 V2 全栈（国内网络可加 --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple）
docker compose -f docker-compose.v2.yml up -d --build

# 3. 检查服务健康状态
curl http://127.0.0.1:8010/healthz
curl http://127.0.0.1:8010/readyz
```

后端容器启动入口 `docker-entrypoint.sh` 会自动执行 `alembic upgrade head`，将数据库升级至最新 `0003_p4_p5_ai (head)`（共 53 张业务表）。

## 3. 初始化平台管理员

V2 禁止硬编码默认生产管理员密码，首次部署请显式执行初始化脚本：

```sh
docker exec atp-v2-backend python scripts/seed_admin.py \
  --username admin \
  --email admin@example.com \
  --password '请替换为高强度强密码'
```

访问前端地址：`http://127.0.0.1:5180`

## 4. 关键环境变量说明

| 变量名 | 说明 | 生产要求 |
| --- | --- | --- |
| `DATABASE_URL` | PostgreSQL 连接串（`postgresql+psycopg://...`） | 指向独立 V2 库 |
| `REDIS_URL` | Redis 连接串 | 启用密码认证 |
| `SECRET_KEY` | JWT 签名密钥 | 必须 >= 32 位高熵随机字符串 |
| `CREDENTIAL_ENCRYPTION_KEY` | 凭据对称加密密钥（Fernet） | 必须独立生成并安全备份 |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` | 可选，Langfuse 可观测配置 | 未配置时自动降级为无外部上报 |

## 5. 备份、恢复与旧库 ETL

### 5.1 备份与恢复
```sh
# 备份
docker exec atp-v2-postgres pg_dump -U atp_v2 -d testplatform_v2 > backup_v2.sql

# 恢复到新库
docker exec -i atp-v2-postgres psql -U atp_v2 -d testplatform_v2_new < backup_v2.sql
```

### 5.2 旧库到 V2 独立 ETL（只读旧库）
```sh
cd backend
python scripts/etl_legacy_to_v2.py \
  --legacy-url "postgresql+psycopg://user:pass@legacy-host:5432/testplatform_dev" \
  --v2-url "postgresql+psycopg://atp_v2:pass@127.0.0.1:5433/testplatform_v2" \
  --dry-run
```
确认对账报告无误后移除 `--dry-run` 执行正式迁移。

## 6. 容器内 Web UI 自动化说明

如需在 Docker 容器内直接运行基于 Playwright 的真实浏览器 UI 自动化用例，请在后端镜像或容器中执行：
```sh
docker exec atp-v2-backend playwright install chromium --with-deps
```
