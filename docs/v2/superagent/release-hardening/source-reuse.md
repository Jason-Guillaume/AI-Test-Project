# SuperAgent V2 可靠性加固 — 开源能力复用与许可证合规清单

本次 V0–V5 可靠性加固严格遵守仓库工程红线（零新增禁止依赖、禁止 LangGraph、禁止 AI/ASR/语音评测依赖、禁止复制 AGPL/GPL/无证源码），全部能力均直接复用现有依赖栈内成熟原语：

| 依赖 / 能力 | 仓库版本 | 许可证 | 本次加固复用位置与用途 |
| --- | --- | --- | --- |
| `pydantic-ai-slim` | `2.77.0` | MIT | 复用 `WrapperModel` 实现 `BudgetEnforcingModel` 逐请求拦截与 `max_tokens` 钳制；复用 `DeferredToolResults(calls=..., approvals=..., metadata=...)` 实现回执先于续跑的崩溃安全恢复 |
| `SQLAlchemy` + `psycopg` | `2.x` / `3.x` | MIT / LGPL-3.0 | 复用 PostgreSQL `SELECT ... FOR NO KEY UPDATE`（`with_for_update(key_share=True)`）、`pg_try_advisory_lock` / `pg_try_advisory_xact_lock` 及唯一约束 `uq_sa_idempotency_scope` 实现原子幂等与并发预算排他锁 |
| `Alembic` | `1.x` | MIT | 复用线性迁移链新增 `add_superagent_reliability_cols` 可逆迁移，零新增表维持 91 表治理基线 |
| `Redis` + `RQ` | `7.4` / `2.x` | BSD-3-Clause | 复用 Redis ZSET Lua 脚本实现分布式并发租约与 `renew_distributed_leases` 续期；复用独立 `rq_worker` 多进程消费验证并发竞争与租约防重 |
| `FastAPI` + `Pydantic` | `0.115+` / `2.x` | MIT | 复用 OpenAPI 自动导出与请求/游标/错误码契约校验 |
| `React` + `TanStack Query` | `18.3.1` / `5.59.16` | MIT | 复用 `useQuery` 缓存失效策略与不可变请求归属令牌隔离并发切页回调 |
| `Ant Design` | `5.29.3` | MIT | 复用 `ConfigProvider` 主题算法（`darkAlgorithm`/`defaultAlgorithm`）及 `Menu`/`Select`/`Input` 共享组件令牌修复全局暗色主题，无侵入式硬编码样式 |
| `Playwright` | `1.64.0` | Apache-2.0 | 复用浏览器路由故障注入、DOM 计算样式断言、多视口溢出校验与 `--trace=on` 证据采集 |
| `Docker / OCI` | 本机 `29.x` | Apache-2.0 | 复用只读根文件系统、non-root（`65534:65534`）、`--cap-drop=ALL`、`--network=none`、不可变 `@sha256` 镜像与超时强杀清理 |

- **许可证台账验证**：已通过 `scripts/quality_gate.py` 第 6 项「禁止依赖、违禁能力与开源许可证台账检查」。
- **新增外部依赖数**：**0**（`backend/requirements.txt` 与 `frontend/package.json` 均无新增包）。
