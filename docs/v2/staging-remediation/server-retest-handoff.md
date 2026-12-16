# Server Retest Handoff — D01 / D02 Remediation R2

- **本地最高判定**：**`LOCAL FIX VERIFIED / SERVER RETEST PENDING`**
- **声明**：本地开发 Agent 不签署服务器验收或授权上线；以下仅作为经审批后服务器验收 Agent 开展独立复测的候选交付包。

---

## 1. 候选版本与提交标识
- **基线分支 / 证据 HEAD**：`feature/knowledge-center-production-integration`（`bd32b80`，原实测代码 SHA `ef240049d904aa6b63d87a5b09492fee3c469cd6`）
- **修复分支**：`fix/staging-d01-d02-remediation`
- **已验证不可变代码 SHA（Tested Code SHA）**：`fd32ba8726e5a70063adef80dfa3d41b3ecb8ddb`（短 SHA `fd32ba8`）
  - `c66c467`：`fix(worker): 统一独立 Worker ORM 模型注册并补齐 D01 冷启动与摘要回归`
  - `fd32ba8`：`fix(deploy): 修复生产 Compose Redis 同容器重启权限缺陷并补充契约测试`
- **纯证据提交（Evidence HEAD）**：本交接文档所在后续独立 `docs(staging-remediation)` commit（不改动任何运行时代码与配置）
- **远端推送状态**：未擅自合并 `main`、未连接或修改任何服务器；是否推送 `fix/staging-d01-d02-remediation` 取决于用户显式推送授权。

---

## 2. 变更文件清单（`bd32b80..fd32ba8`）

| 文件 | 变更类型 | 说明 |
|---|---|---|
| `backend/app/core/model_registry.py` | 新增（45 行） | 全平台唯一 V2 ORM 模型集中注册入口，提供 `register_all_models(validate_foreign_keys=True)`，零 FastAPI 依赖 |
| `backend/alembic/env.py` | 修改（+4/-20） | 复用 `register_all_models(validate_foreign_keys=True)`，消除重复模型列表 |
| `backend/app/workers/rq_worker.py` | 修改（+4/-1） | `register_all_handlers()` 启动前调用 `register_all_models(validate_foreign_keys=True)`（同时覆盖 `scheduler_entry.py`） |
| `backend/app/modules/knowledge/summaries/worker.py` | 修改（+16/-6） | 新增 `_mark_rows_failed()`，确保前置项目/模型解析失败时关联摘要行同步落盘 `failed`，不残留 `queued` |
| `deploy/compose.production.yml` | 修改（+10/-3） | `redis` 启动命令将动态配置迁出 `/tmp` 至 `/run/redis/redis.conf`（目录 `0750 root:redis`，启动前 `rm -f`，文件 `0600 redis:redis`），保留认证、AOF 持久化与非 root 运行 |
| `backend/tests/knowledge/test_worker_metadata_and_summary_e2e.py` | 新增（374 行） | 覆盖 LD-D01-01~07 的独立冷启动子进程与真实 Redis RQ Worker 端到端回归 |
| `backend/tests/test_production_readiness.py` | 修改（+14 行） | 新增 D02 生产 Compose Redis 重启安全契约静态校验 |

---

## 3. 镜像、部署配置、数据库与回滚兼容性
- **镜像构建需求**：
  - 需基于 `fd32ba8` 重新构建后端 API/Worker 镜像（包含 `model_registry.py`、`rq_worker.py`、`summaries/worker.py`、`alembic/env.py` 修复）。
  - 前端代码零改动，但建议按规范随候选 SHA 统一标记版本。
  - Redis 镜像仍为 `redis:7.4.2-alpine`（仅更新 `deploy/compose.production.yml` 启动命令）。
- **数据库与迁移兼容性**：
  - 0 新增业务表、0 Alembic 迁移变动；保持 103 张数据库表（102 ORM 模型表 + `alembic_version`）与单一 head `harden_knowledge_summaries_idx`。
  - 支持直接向原 SHA `ef24004` 无损回滚（无 schema/数据格式破坏）。
- **安全门禁与 Fixture 边界**：
  - 未放宽任何 SSRF、权限、租约、预算或认证门禁；`ENVIRONMENT=production` 下严禁启用 `test_double`。
  - 本地 D01-05 使用仓库既有 `test_double`（仅 `ENVIRONMENT=test` 允许），预算外部调用为 0。

---

## 4. 需由服务器验收 Agent 在 Staging 实网复核的项目
1. **D01 实网复核**：
   - 在新镜像下冷启动独立 `background-worker` / `rq-worker` / `agent-worker`，确认 `Base.metadata` 注册完整（102 ORM 表，含 `model_configs`）且不导入 `app.main`。
   - 空 `model_configs` 下复测 `POST summary-jobs`（`allow_extractive_fallback=false` 与 `true`）：确认 0 `NoReferencedTableError`、Job 与 `knowledge_summaries` 终态一致（无永久 `queued`）。
   - 若 Staging 具备经批准的受控模型/测试端点，继续完成原被阻断的 D01-D/E 与预算端到端实网验收；若无批准 fixture，保持该子项为 `BLOCKED`。
2. **D02 实网复核（关键：Linux 内核 `fs.protected_regular >= 1` 环境）**：
   - 使用更新后的 `deploy/compose.production.yml` 冷启动 Staging Redis，验证 `/run/redis`（`0750 root:redis`）、`/run/redis/redis.conf`（`0600 redis:redis`）、非 root `redis` 进程与认证生效。
   - 对**同一个 Redis Container ID** 连续执行至少 2 次 `docker stop && docker start`（不 recreate、不手工改权限），确认无 `Permission denied`、`RestartCount=0`、`/readyz` 自动由 503 恢复 200、AOF 数据与调度器 leader lock 自动恢复。
3. **未决输入说明**：
   - 本轮本地未收到服务器脱敏 handoff 包（`D01.md` / `D02.md` / `SHA256SUMS`），复测时请由服务器验收 Agent 直接对照其原始服务器证据校验。
