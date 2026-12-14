# 数据库、队列与部署迁移及回滚手册

本文档约束 AI-Test-Project V2 生产升级过程中的数据库 Schema 兼容窗口、旧队列 `atp_execution` 排空与双消费过渡策略，以及异常回退红线。所有实际生产切换必须事先完成独立环境恢复演练并获得正式变更审批，详见 [单机部署、回滚与服务器验收](./server-acceptance.md)。

---

## 1. 数据库 Schema 迁移与兼容窗口

1. **单一执行入口**：生产 Compose（[compose.production.yml](../../../deploy/compose.production.yml)）通过独立 `migrate` 服务执行一次性 `python -m alembic upgrade head`。`backend`、`scheduler` 及全部 RQ Worker 均将 `RUN_MIGRATIONS` 置为 `"false"`，禁止多进程并发建表或隐式升级。
2. **单一 head 门禁**：升级前必须在候选镜像中核验 `python -m alembic heads` 仅返回唯一 head，且与当前生产库 `alembic_version` 处于同一线性演进链上。
3. **升级前强制备份与恢复校验**：
   - 使用 [backup.sh](../../../deploy/scripts/backup.sh)（或等价只读凭据命令）在静止时间点执行 `pg_dump -Fc`，留存 `images.txt`、`alembic-revision.txt`、`volumes.txt` 与 `SHA256SUMS`。
   - 必须在全新独立空库执行 `pg_restore --exit-on-error --no-owner`，核对关键表行数、历史步骤尝试日志元数据、报告链接与既有密文解密成功后，方可批准升级。
4. **禁止自动降级**：紧急回滚时**严禁自动执行 `alembic downgrade`**。若目标旧镜像可向前兼容新 Schema（仅新增可空列、新增表或兼容索引），直接切换应用镜像即可；若存在不可逆结构变更，必须先停止新写入并隔离故障环境，经人工审批后在独立命名空间恢复整套匹配快照，再核对切换窗口内写入差异。

---

## 2. 旧队列 `atp_execution` 排空与双消费过渡

V2 运行时已将单队列拆分为三条逻辑隔离队列，同时保留旧队列消费能力以避免升级丢单：

| 逻辑通道 | 队列名称 | 对应生产服务 | 过渡兼容说明 |
|---|---|---|---|
| Agent 交互与执行 | `atp_agent` | `agent-worker` | 独立消费池，不与长流水线竞争 |
| 流水线与重型执行 | `atp_pipeline` + `atp_execution` | `rq-worker` | `RQ_QUEUES=atp_pipeline,atp_execution`，同时兼容排空历史队列任务 |
| 后台索引与维护 | `atp_background` | `background-worker` | 低优先级有界并发 |

**升级切换顺序**：
1. 暂停新定时调度（停止旧版 `scheduler`），等待在途高危或不可逆步骤进入终态或人工审批点。
2. 记录 `atp_execution`、`atp_agent`、`atp_pipeline`、`atp_background` 当前队列长度、延迟重试与未确认外部动作。
3. 启动新版 `migrate` 与服务栈后，通过 [healthcheck.sh](../../../deploy/scripts/healthcheck.sh) 确认 `scheduler` 主锁 TTL 有效、全部 Worker 已注册且 `atp_execution` 积压持续清零。
4. 仅在确认无旧版生产者写入且 `atp_execution` 连续归零后，后续版本才可评估移除旧队列消费配置。

---

## 3. 加密密钥轮换与配置兼容性

1. 升级必须沿用既有 `V2_ENCRYPTION_KEY` 与 `V2_ENCRYPTION_KEY_ID`（参见 [production.env.example](../../../deploy/env/production.env.example)）；**严禁在容器重启或常规发版时随手生成新密钥**。
2. 如需轮换主加密密钥：
   - 将新 Fernet 密钥填入 `V2_ENCRYPTION_KEY`，更新 `V2_ENCRYPTION_KEY_ID`（如 `prod-k2`），并将旧主密钥移入 `V2_ENCRYPTION_PREVIOUS_KEYS`（逗号分隔，不可与新主密钥重复）。
   - 上线后验证历史密文可读、新写入密文可回读，再按计划对历史密文执行受控重加密，确认全部密文完成迁移并过保留期后方可移除旧密钥。
3. 生产配置采用 fail-closed 机制（由 `backend/app/core/config.py` 与 [check_production.py](../../../deploy/check_production.py) 双重校验）：缺失凭据、使用已知开发回退密钥或其派生 Fernet 密钥、主/历史密钥重复、复用 PG/Redis 密码或非 HTTPS 公开地址均会直接拒绝启动。

---

## 4. 受控回滚流程与不可违背红线

1. **预演检查（默认 dry-run）**：
   ```sh
   COMPOSE_PROJECT_NAME=atp-prod ENV_FILE="$PREVIOUS_SECURE_ENV_FILE" deploy/scripts/rollback.sh --dry-run
   ```
2. **确认兼容边界**：核对当前数据库 `alembic current` 是否被回退目标镜像兼容，核对新队列（`atp_agent` / `atp_pipeline` / `atp_background`）是否已排空（旧版镜像仅消费 `atp_execution`，切勿在未排空新队列时直接切回旧版导致任务滞留）。
3. **执行应用层回退**：获得变更审批后，使用指向已验证旧镜像摘要的 `ENV_FILE` 执行：
   ```sh
   COMPOSE_PROJECT_NAME=atp-prod ENV_FILE="$PREVIOUS_SECURE_ENV_FILE" deploy/scripts/rollback.sh --execute
   COMPOSE_PROJECT_NAME=atp-prod ENV_FILE="$PREVIOUS_SECURE_ENV_FILE" deploy/scripts/healthcheck.sh
   ```
4. **回滚红线**：
   - 禁止自动执行 `alembic downgrade`；
   - 禁止删除或清空 `atp_v2_pgdata`、`atp_v2_redisdata`、`atp_v2_storage`、`atp_v2_allure_reports`、`atp_v2_workspaces` 数据卷；
   - 禁止自动重放结果未知的非幂等外部动作（如外部扫描、通知或第三方写入）。
