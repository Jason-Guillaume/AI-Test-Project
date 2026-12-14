# 同 SHA 回归测试与门禁结果（Test Results）

[返回当前工程入口](../current.md) · [性能基准结果](performance-results.md) · [发布判定](release-decision.md)

## 1. 测试执行环境与目标提交

| 项 | 实际记录 |
| --- | --- |
| 验证分支 | `codex/runtime-reliability` |
| 代码冻结与全量回归 SHA | `921535243cfb00ce1021246cee2ec3cfebe14783` |
| 隔离数据库 | `postgresql+psycopg://postgres:***@127.0.0.1:56439/testplatform_v2_test`（`atp-runtime-pg`，PG 16） |
| 隔离 Redis | `redis://127.0.0.1:56440/0`（`atp-runtime-redis`，Redis 7） |
| 执行环境 | macOS / Python 3.14.5 (`backend/.venv`) / Node v24.22.3 |

## 2. 本地全量质量门禁（同 SHA `9215352` 实测）

执行命令：

```sh
TEST_DATABASE_URL="postgresql+psycopg://postgres:fixture@127.0.0.1:56439/testplatform_v2_test" \
REDIS_URL="redis://127.0.0.1:56440/0" \
python3 scripts/quality_gate.py
```

总耗时：`17m59s`；退出码：`0`。逐项结果：

| 序号 | 门禁项 | 状态 | 实测摘要 |
| --- | --- | --- | --- |
| 1 | Ruff 静态检查与圈复杂度 (`C901 <= 15`) | `PASS` | `All checks passed!` |
| 2 | Import Linter 架构边界 | `PASS` | `Contracts: 3 kept, 0 broken.` |
| 3 | 前后端 AST 循环依赖检查 | `PASS` | 后端 15 个模块、前端 241 个节点，0 循环 |
| 4 | 命名、行数、函数长度、Alembic 与豁免校验 | `PASS` | 全部文件与函数符合红线，无阶段名/超行违规 |
| 5 | Python 语法与失效导入检查 | `PASS` | 全仓库语法与导入通过 |
| 6 | 禁止依赖与许可证台账检查 | `PASS` | 无 `langgraph`/`jiwer`/`funasr` 及违禁许可证 |
| 7 | 前后端 OpenAPI 与 TS 契约一致性 | `PASS` | 实时 OpenAPI（411 路径）、`frontend/openapi.json`、`schema.d.ts` 完全一致 |
| 8 | 前端 TypeScript / ESLint / 单测 / 生产构建 | `PASS` | `tsc -b --noEmit` 0 error、`eslint --max-warnings=0` 0 warning、`node --test` **18/18 PASS**、`vite build` PASS |
| 9 | 生产部署契约与配置校验 | `PASS` | `deploy/check_production.py` 模板一致性、双档位容量渲染、网络隔离与 17 组负向凭据拦截全通过 |
| 10 | Alembic 升降级与空库初始化 | `PASS` | 单一 head `pipeline_attempt_history`；空库 `upgrade head -> downgrade -1 -> upgrade head` 全通过 |
| 11 | 后端 pytest 全量回归 | `PASS` | **295 passed, 0 failed**, 16 warnings（耗时 `1011.67s`） |

## 3. 专项验证与补充检查（同 SHA `9215352`）

| 验证项 | 命令 | 退出码 | 状态 | 摘要 |
| --- | --- | --- | --- | --- |
| 运维脚本语法与 dry-run | `bash -n deploy/scripts/*.sh && deploy/scripts/backup.sh --dry-run && deploy/scripts/rollback.sh --dry-run && ! deploy/scripts/rollback.sh --downgrade` | `0` | `PASS` | 语法通过，回滚脚本强制阻断 `--downgrade` |
| RQ 序列化与入口兼容 | `DefaultSerializer` 往返 + `import_attribute` + `signature.bind`（5 条路径）+ `alembic heads` | `0` | `PASS` | 5/5 路径可解析，OpenAPI 411 路径，单 head `pipeline_attempt_history` |
| 文档相对链接巡检 | 扫描 `docs/v2/{current,history}.md` 与 `docs/v2/runtime-reliability/*.md` | `0` | `PASS` | 87 处相对链接，0 死链 |
| 受控性能基准 | `scripts/benchmark_runtime_reliability.py` | `0` | `PASS` | 见 [performance-results.md](performance-results.md) |

## 4. 历史证据与未在本机执行的外部/端到端项（严格区分）

- **历史证据（不计入本次同 SHA 放行依据）**：2026-12-09 回归记录 238 项后端测试、10 项前端单测、15 项 Chromium 旅程（已归档于 [history.md](../history.md)）。
- **本机未执行 / 待隔离栈或服务器验收项（`NOT RUN`）**：
  - Playwright 浏览器端到端套件（Chromium / Firefox / WebKit）：当前隔离环境未拉起前后端完整 Web 栈，本次已完成 E2E 用例适配与 TS/Lint 静态校验，实际浏览器运行列入服务器/独立预发栈验收（见 [server-acceptance.md](server-acceptance.md)）。
  - 真实外部 LLM 供应商路由、授权外部 MCP 审批流、真实通知渠道、2,000 用例服务器负载测试、宿主机 TLS/防火墙与 `pg_restore` 实库恢复演练：均需单独授权与独立环境预算，严禁在本地开发阶段自动触发，状态为 `NOT RUN (SERVER ACCEPTANCE PENDING)`。
