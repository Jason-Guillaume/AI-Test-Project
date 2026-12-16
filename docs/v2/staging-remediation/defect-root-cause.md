# D01 / D02 缺陷根因分析报告

- **阶段**：Staging Remediation R2（仅修复，不开发新功能）
- **基线分支 / 证据 HEAD**：`feature/knowledge-center-production-integration`（`bd32b80`，原实测代码 SHA `ef240049d904aa6b63d87a5b09492fee3c469cd6`）
- **修复分支 / 候选代码 SHA**：`fix/staging-d01-d02-remediation`（`fd32ba8726e5a70063adef80dfa3d41b3ecb8ddb`）
- **说明**：本次本地工作区未收到服务器交付的脱敏 handoff 压缩包（`D01.md` / `D02.md` / `SHA256SUMS`），以下分析基于《AI-Test-Project — D01/D02 已确认缺陷修复执行方案》记录的服务端运行事实与本地独立复现结果，未编造任何缺失日志或摘要。

---

## 1. D01（P1）：独立 RQ Worker ORM Metadata 注册缺失

### 1.1 服务端确认事实
- PostgreSQL 实际存在空的 `model_configs` 表（非缺失数据库迁移）。
- API 进程已注册 `model_configs`；独立 RQ Worker 进程加载 handlers 后仅注册 66 张表，不含 `model_configs`。
- 手工 import `app.modules.agents.models` 后 `model_configs` 出现在 `Base.metadata`。
- 独立 Worker 执行 `backend/app/modules/knowledge/summaries/worker.py:166`（`_snapshot_job_inputs` 的 `db.commit()` flush）时抛出 `sqlalchemy.exc.NoReferencedTableError`（涉及 `knowledge_summaries.model_config_id -> model_configs`），导致 Job 失败而 `knowledge_summaries` 行永久停留在 `queued`。

### 1.2 源码位置与根因
1. **模型注册入口割裂**：
   - `backend/alembic/env.py` 显式导入全部 19/20 个 ORM 模型模块（注册 102 张 ORM 表）。
   - `backend/app/main.py` 通过加载 16 个业务 Router 间接导入全部 102 张 ORM 表。
   - `backend/app/workers/rq_worker.py` 仅导入 `HANDLER_MODULES`（5 个业务执行器模块），没有统一 ORM 注册机制。由于 `knowledge` 模块严禁反向导入 `agents` 模块（由 Import Linter 架构边界锁死），`app.modules.agents.models`（声明 `model_configs` 表）从未被独立 RQ Worker 导入。
2. **本地基线复现**：
   - 在全新独立 Python 进程（不导入 `app.main`）中执行 `app.workers.rq_worker.register_all_handlers()`：
     - `METADATA_TABLE_COUNT = 66`（与服务端证据完全一致）
     - `HAS_MODEL_CONFIGS = False`
     - `Base.metadata.sorted_tables` 立即抛出：`sqlalchemy.exc.NoReferencedTableError: Foreign key associated with column 'knowledge_bases.active_embedding_model_id' could not find table 'model_configs' with which to generate a foreign key to target column 'id'`。
3. **前置初始化失败时的摘要状态一致性缺口**：
   - `backend/app/modules/knowledge/summaries/worker.py` 的 `_snapshot_job_inputs` 在项目归档/删除或 `resolve_effective_summary_model` 异常时直接返回失败或抛出异常，未同步把关联 `queued/running` 的 `KnowledgeSummary` 行更新为 `failed`。

### 1.3 最小修复方案（Commit `c66c467`）
- 新增全平台唯一 ORM 模型注册入口 `backend/app/core/model_registry.py`（仅导入声明式 ORM 模型模块，严禁导入 FastAPI 路由），提供 `register_all_models(validate_foreign_keys=True)`，冷启动阶段直接校验 `Base.metadata.sorted_tables`。
- `backend/alembic/env.py` 与 `backend/app/workers/rq_worker.py`（`register_all_handlers()` 开头，同时被 `scheduler_entry.py` 复用）统一调用 `register_all_models(validate_foreign_keys=True)`，形成单一事实源。
- `backend/app/modules/knowledge/summaries/worker.py` 新增 `_mark_rows_failed()`，确保前置项目不可用或模型解析异常时，同步将关联未终态摘要行落盘为 `failed`，彻底消除“Job failed 但 summary 永久 queued”。

---

## 2. D02（P1）：生产 Compose Redis 同容器重启权限缺陷

### 2.1 服务端确认事实
- Staging Redis 原容器 `stop/start` 后 `/readyz` 由 `200` 变为 `503`，容器退出码 `1`，`RestartCount` 升至 `10`，日志报 `sh: can't create /tmp/redis.conf: Permission denied`。
- 重启前 `/tmp/redis.conf` 为 mode `0600`、owner `redis:redis`；新建容器因为 `/tmp` 为空才能启动成功。

### 2.2 源码位置与根因
- 源码位置：`deploy/compose.production.yml` `services.redis.command`（原 L89-L97）：
  ```sh
  umask 077
  printf 'requirepass %s\nappendonly yes\n' "$REDISCLI_AUTH" > /tmp/redis.conf
  chown redis:redis /tmp/redis.conf
  exec docker-entrypoint.sh redis-server /tmp/redis.conf
  ```
- **机制根因**：
  1. 首次启动时，容器默认以 `root`（UID 0）运行，`/tmp` 为 world-writable sticky 目录（`drwxrwxrwt root:root`）。`> /tmp/redis.conf` 创建文件后被 `chown redis:redis` 改为 `-rw------- 1 redis redis`，随后 `docker-entrypoint.sh` 降权为 `redis` 运行 `redis-server`。
  2. 同容器 `docker stop && docker start` 时，容器可写层保留了 `/tmp/redis.conf`（owner `redis:redis`）。在标准 Linux 生产/Staging 宿主机内核默认开启 `fs.protected_regular >= 1`（通常为 `2`）的条件下，内核禁止**包括 `root` 在内的任何进程**使用 `O_CREAT` 打开位于 world-writable sticky 目录（`/tmp`）且由其他用户拥有的普通文件，直接返回 `EACCES: Permission denied`。
- **本地环境差异说明**：
  - 本地 macOS Docker Desktop Linux VM 默认 `fs.protected_regular = 0`，因此在本地默认 VM 上同容器重启基线容器不会触发 `EACCES`，但容器内实测确认了完全一致的先决状态：`/tmp` 为 `drwxrwxrwt root:root`、`/tmp/redis.conf` 为 `-rw------- 1 redis redis`、`PID 1` 为 `redis`。需在 Linux 宿主机（`fs.protected_regular >= 1`）的 Staging 验收中最终复核同容器重启通过。

### 2.3 最小修复方案（Commit `fd32ba8`）
- 修改 `deploy/compose.production.yml` 中 `redis` 启动命令：
  1. 彻底离开 world-writable sticky 目录 `/tmp`，改用受控私有目录 `/run/redis`（`/run` 在 Alpine 镜像中默认存在且权限为 `0755 root:root`）；
  2. 先创建并显式收敛目录权限 `mkdir -p /run/redis && chown root:redis /run/redis && chmod 0750 /run/redis`；
  3. 每次启动前 `rm -f /run/redis/redis.conf` 清理旧文件，再设 `umask 077` 写入配置并收敛文件权限 `chown redis:redis`、`chmod 0600`；
  4. 保留 `requirepass`、`appendonly yes`、`atp_v2_redisdata:/data`、内网 `data` 隔离、非 root `docker-entrypoint.sh redis-server` 降权运行与密码防日志回显。
