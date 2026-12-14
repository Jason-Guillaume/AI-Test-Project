# 单机部署、回滚与服务器验收

**状态：待授权验收。** 本地只渲染部署契约。以下步骤由获授权的操作员在独立环境演练，任何生产迁移或切换均需另行批准。禁止把真实值、令牌、请求头或未脱敏截图写入验收记录。

## 环境和容量

开发仍用 `docker compose -f docker-compose.v2.yml up`（变量模板见 [development.env.example](../../../deploy/env/development.env.example)），调试端口仅监听回环地址。可选服务默认关闭。生产使用独立的 [Compose 文件](../../../deploy/compose.production.yml) 与 [生产变量模板](../../../deploy/env/production.env.example)，不要叠加开发配置。两个配置即使卷名相同，也必须指定不同项目名。已有卷先核对来源、属主和版本，禁止直接把旧生产卷挂到新环境。数据库与队列升级兼容边界及回滚红线详见 [迁移与回滚手册](./migration-and-rollback.md)。

记录候选 SHA、镜像摘要、主机核数、内存和磁盘余量、现有服务与端口、浏览器版本、队列年龄和深度、重试和审批积压、数据库 revision、DNS、TLS 和防火墙。按实测选择容量。以下是压力测试起点，未经目标主机验证。

| 档位 | V2_AGENT_CONSUMERS | V2_PIPELINE_CONSUMERS | 后台进程 | V2_EXECUTION_MAX_WORKERS | V2_PROVIDER_LIMIT |
|---|---:|---:|---:|---:|---:|
| 受限 | 1 | 1 | 1 | 3 | 2 |
| 均衡 | 2 | 1 | 1 | 4 | 2 |

每个 API 和调度器默认 1 核、1 GiB，每个 Agent 或流水线进程 1 核、2 GiB，后台 1 核、1 GiB。用 V2_API_CPUS、V2_API_MEMORY、V2_WORKER_CPUS、V2_WORKER_MEMORY、V2_BACKGROUND_MEMORY 调整。另为 PostgreSQL、Redis、浏览器共享内存、前端和宿主机预留资源。核对项目并发、步骤超时、CPU 和内存限制及模型预算。每容器轮转 5 份 20 MiB 运行日志。流水线产物另行监测磁盘增长，按既有保留策略归档，不删除活跃任务或保全证据。

## 配置与预检

1. 在受控密钥服务保存变量，使用仓库外权限为 0600 的文件注入。V2_API_IMAGE、V2_WORKER_IMAGE、V2_FRONTEND_IMAGE 指向同一候选构建的不可变镜像摘要。核验数据库和 Redis 镜像摘要、修补状态及许可证，未审核不得投产。后端以 UID 10001 运行，预先验证数据卷写权限。前端只读挂载报告。不要挂宿主 Docker 套接字。脚本进程代理无法提供强网隔离，运行不受信脚本前必须另验独立 OCI 环境、出网控制和允许镜像。
2. V2_POSTGRES_PASSWORD、V2_REDIS_PASSWORD 使用各自独立的高熵随机串，至少 24 个随机字节转十六进制，避免 URL 和 Redis 配置转义。V2_SECRET_KEY 使用独立的至少 32 字节高熵随机材料。V2_ENCRYPTION_KEY 使用有效 Fernet 密钥。沿用既有密钥及 V2_ENCRYPTION_KEY_ID，轮换时在 V2_ENCRYPTION_PREVIOUS_KEYS 保留逗号分隔的旧钥，验证旧密文可读和新密文回读后再按保留期退役。不得随容器重启换钥。密钥与备份分开保管。
3. V2_PUBLIC_APP_BASE_URL 与 V2_CORS_ORIGINS 填写 HTTPS 地址和明确来源列表。独立报告域可配 V2_PUBLIC_REPORT_BASE_URL。仅前端回环端口 V2_FRONTEND_PORT（默认 5180）交由宿主 TLS 代理转发，SSE 关闭缓存和缓冲、读超时至少 600 秒，核验首帧、心跳和断线续读。数据库与 Redis 只连隔离数据网，Redis 使用密码认证及 AOF。此方案限可信单机网络，跨主机必须另配加密传输和访问控制。
4. 在仓库根目录执行下列只读检查。首条使用独立随机合成凭据，第二条仅验证配置，禁止将完整渲染输出保存到日志。确认部署命名空间未被占用。

```sh
backend/.venv/bin/python deploy/check_production.py
docker compose -p atp-acceptance --env-file "$SECURE_ENV_FILE" -f deploy/compose.production.yml config -q
```

## 备份、启动和回退

- 暂停新作业和调度，等待旧进程排空，核对所有队列、延迟重试、在执行项、审批记录和未确认外部动作。保留旧 atp_execution 消费能力。按同一静止时间点执行 [backup.sh](../../../deploy/scripts/backup.sh)（支持 `--dry-run` 预演）备份数据库、镜像摘要与 Alembic revision，并另行备份 Redis 持久化卷、产物、报告、工作区与配置，记录校验和。PG 使用 `pg_dump -Fc`，在全新空库用 `pg_restore --exit-on-error --no-owner` 恢复，核对 revision、关键表行数、历史重试日志摘要、报告可读性和密文解密。验证过程禁止连接生产库。
- 备份恢复验收和迁移授权完成后，仅在全新隔离项目执行 `docker compose -p atp-acceptance --env-file "$SECURE_ENV_FILE" -f deploy/compose.production.yml up -d`。该命令会触发单次 migrate。核验其退出码为 0 和单一 head，API、Worker、调度器不自行升级。随后运行 [healthcheck.sh](../../../deploy/scripts/healthcheck.sh) 确认 `/healthz` 和 `/readyz`、调度器主锁 TTL、每个 Worker 的 RQ 注册、实际消费者数、队列和旧任务消费。重启策略仅处理进程退出，健康异常需告警处置。
- 若迁移失败或证据不一致，停止放量并保留失败现场。按 [迁移与回滚手册](./migration-and-rollback.md) 评估兼容边界，使用 [rollback.sh](../../../deploy/scripts/rollback.sh)（默认 `--dry-run`，审批后加 `--execute`）受控回退到经验证可读当前 schema 的旧镜像与配置；回退前排空新队列并确认任务所有权，旧版仅消费旧队列。无法兼容时先隔离故障环境，审批后在独立命名空间恢复整套匹配快照，核对切换窗口内写入差异。禁止自动降级、清卷或重放结果未知的外部动作。

## 验收清单

- 在明确的供应商授权、令牌与费用预算内，验证快速对话和规划、执行、审核模型路由，检查真实工具、流式输出、取消、结构化响应及成本。验证获准 MCP 的发现、批准、拒绝与恢复。仅在获准时验证通知、安全测试仓库检出和 Allure 发布。
- 隔离环境中执行多进程重连、杀停 Worker、短时 Redis 中断及恢复，确认无重复非幂等动作、无越权回放、无过期写入、无日志泄漏，验证两个独立 Agent 与长流水线重叠执行。
- 用约 2,000 条受控用例叠加 Agent 任务，记录队列等待、端到端耗时、资源峰值、数据库及 Redis 请求、事件到达时间、日志字节和磁盘余量。按样本量报告范围或 p50/p95。用 Chromium、Firefox、WebKit 分别记录实际通过、失败和未执行旅程。
- 留存脱敏证据、候选版本、失败项、风险接受人及回滚演练结果。由运行负责人及验证负责人签署放行或阻断决定。服务器验收通过仍需独立上线授权。
