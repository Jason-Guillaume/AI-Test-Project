# SuperAgent V2 可靠性加固 — 本地自动化与浏览器实测结果（L01–L06）

> **测试环境**：macOS 本机受控隔离环境；PostgreSQL 16（`127.0.0.1:5433/testplatform_v2_test`）、Redis 7.4（`127.0.0.1:6380`）、Docker 29.x（缓存不可变镜像 `ai-test-project-backend@sha256:142496681d4b0bea47a4d7631fdf012a208fee0c7b047ca77e02ac6ee04c114b`）、Node `v24.21.0`、Python `3.14.5`（`pydantic-ai-slim 2.77.0`）。  
> **脱敏声明**：所有命令与实测输出均不含真实生产密钥、Token 或外部凭据。

## 本地门禁 L01–L06 汇总

| 门禁 | 覆盖范围 | 状态 | 核心实测结果 |
| --- | --- | --- | --- |
| **L01** | V0 长会话最新页分页、游标校验、前端竞态单测 | **PASS** | `test_superagent_conversation_pagination.py`（260 条消息 + 并发插入 6 页无漏无重 + 422 非法游标 + 跨项目/用户 404 + LLM 24 条窗口解耦）通过；前端 5/5 单元测试通过 |
| **L02** | V1 消息级幂等、409 冲突、并发标签页与 Auto 单次路由 | **PASS** | `test_superagent_idempotency_and_single_routing.py` + `test_superagent_auth_routing_and_conversations.py` 全部通过（Auto 澄清+委派仅调用 2 次 Supervisor） |
| **L03** | V2 审批执行分离、回执先于续跑、不确定态与崩溃恢复 | **PASS** | `test_superagent_approval_receipts_and_faults.py` + `test_superagent_durable_and_continuation.py` 全部通过（回执落盘后崩溃零重复执行，模糊异常转 `uncertain` 人工对账） |
| **L04** | V3 逐请求预算预占、Decimal 成本、并发行锁、纯会话防绕过与租约围栏 | **PASS** | `test_superagent_budget_and_lease_accounting.py` + `test_superagent_sandbox_budget_and_artifacts.py` + `test_superagent_readiness.py` 全部通过（3 线程并发零超支、多轮工具递增 `request_seq`、`actual_billed_cost_usd=None`） |
| **L05** | V4/V5 真实浏览器 Playwright E2E（含 `--trace=on`、暗色计算 RGB 断言与多视口）+ OCI 超时清理 + 双真实 RQ 进程并发竞争 | **PASS** | Playwright 5/5 用例全部通过（1.3m，0 `pageerror`，11 张实测截图，全部生成 trace）；`test_superagent_rq_and_oci_safeguards.py` 2/2 通过 |
| **L06** | 全仓库质量门禁 `python3 scripts/quality_gate.py`（含 91 表治理基线、Alembic 升降级与定时 CI/Git/Allure 回归） | **PASS** | **10/10 门禁全通过**；后端全量回归 **`103 passed, 1 warning in 411.37s`** |

---

## 1. 全量质量门禁实测输出（L06）

**执行命令**：
```sh
REDIS_URL="redis://127.0.0.1:6380/0" python3 scripts/quality_gate.py
```

**实测输出（原文摘录）**：
```text
[PASS] 1. Ruff 静态检查与复杂度
  All checks passed!
[PASS] 2. Import Linter 架构边界
  Contracts: 3 kept, 0 broken.
[PASS] 3. 前后端循环依赖检查
  前后端循环依赖检查通过（后端模块 15 个，前端节点 147 个）
[PASS] 4. 命名、行数、函数长度与豁免校验
  文件命名、物理行数、函数长度与豁免表检查全部通过
[PASS] 5. 语法与失效导入检查
  全仓库 Python 语法与失效导入检查通过
[PASS] 6. 禁止依赖与许可证台账
  禁止依赖、违禁能力与开源许可证台账检查通过
[PASS] 7. 前后端 OpenAPI 契约一致性
  前后端 OpenAPI 契约完全一致
[PASS] 8. 前端 TS/ESLint/单测
  前端 TypeScript、ESLint 与单元测试全部通过
[PASS] 9. Alembic 升降级与空库初始化
  Alembic 单一 head、空库初始化与 upgrade/downgrade/re-upgrade 全通过
[PASS] 10. 后端 pytest 全量回归
  103 passed, 1 warning in 411.37s (0:06:51)

全部 10 项本地工程质量门禁全部通过！
```

---

## 2. Playwright 真实浏览器端到端回归与截图证据（L05）

**执行方式**：在隔离测试库 `testplatform_v2_test` + 隔离 Redis DB 3 启动真实 FastAPI (`127.0.0.1:8019`) 与 Vite (`127.0.0.1:5174`)，执行：
```sh
cd frontend && E2E_BASE_URL="http://127.0.0.1:5174" E2E_ADMIN_USER="admin" E2E_ADMIN_PASSWORD="<redacted>" \
  E2E_SCREENSHOT_DIR="../docs/v2/superagent/release-hardening/screenshots" \
  npx playwright test e2e/superagent-release-hardening.spec.ts e2e/superagent-usability.spec.ts --trace=on
```

**实测输出**：
```text
Running 5 tests using 1 worker

  ✓  1 e2e/superagent-release-hardening.spec.ts:44:1 › V0/V1/V4 长对话游标分页、暗色全局菜单修复、A->B 切页竞态与瞬时 502 草稿保留 (27.3s)
  ✓  2 e2e/superagent-release-hardening.spec.ts:184:1 › V2/V3/V4 不确定审批人工对账界面与估算/权威账单分离展示验收 (19.9s)
  ✓  3 e2e/superagent-usability.spec.ts:23:1 › 对话优先首页、零任务污染追问、任务过渡、窄屏与双主题验收 (9.1s)
  ✓  4 e2e/superagent-usability.spec.ts:81:1 › 业务页持久上下文助手、友好上下文名称、刷新恢复与跨项目隔离 (10.1s)
  ✓  5 e2e/superagent-usability.spec.ts:145:1 › 三栏协作工作台：可折叠右栏、诊断页签与结构化草稿编辑入库 (9.4s)
  5 passed (1.3m)
```

**关键断言与实景截图清单（均位于 `docs/v2/superagent/release-hardening/screenshots/`）**：
- `long-history-light-1440.png`：260 条持久化历史消息默认加载最新 50 条（展示第 260 条、隐藏第 1 条），提供「加载更早消息」按钮，翻页后第 205 条可见且零重复。
- `dark-theme-menu-fixed-1440.png`、`dark-theme-narrow-1024.png`：暗色模式下实测计算 RGB 校验通过（`.atp-sidebar .ant-menu-sub.ant-menu-inline` 与 `.atp-topbar .ant-select-selector` 均为深色底 `R/G/B < 60`，`.atp-topbar .ant-btn-text` 为高对比亮色文字 `R > 180`），1024/1440/1920px 零横向溢出。
- `workbench-uncertain-and-usage-light-1440.png`、`workbench-uncertain-and-usage-dark-1440.png`：不确定审批卡片明确展示「结果不确定」「外部副作用可能已经发生，禁止直接重复执行」「核对确认已完成」「升级人工处理」（无盲目重试按钮），右栏执行监控清晰分离「已消耗 Token / 预留中 Token / 不确定占用 Token / 价目估算成本 / 权威账单成本（供应商未提供）」。
- 其余可用性回归截图：`chat-home-light-1440.png`、`chat-conversation-dark-1440.png`、`context-assistant-1440.png`、`workbench-collaboration-1440.png`、`workbench-draft-editor-1440.png`、`workbench-narrow-1024.png`。
- Playwright Trace 文件留存于本地 `frontend/e2e/artifacts/*/trace.zip`（未提交二进制大包至 Git，可随时通过 `npx playwright show-report e2e/report` 回放）。

---

## 3. OCI 隔离边界与双真实 RQ 进程并发验证（V4）

**执行命令**：
```sh
cd backend && REDIS_URL="redis://127.0.0.1:6380/0" .venv/bin/pytest -q tests/test_superagent_rq_and_oci_safeguards.py
```

**实测输出**：
```text
..                                                                       [100%]
2 passed, 1 warning in 35.44s
```

**覆盖项**：
- 校验 `docker-compose.v2.yml` 未挂载 `/var/run/docker.sock`、默认配置 fail-closed（`enabled=False`）、定时流水线执行器注册不受影响；
- 使用真实不可变 `@sha256` OCI 镜像执行 20 秒休眠脚本并施加 2 秒超时：确认 `timed_out=True`、`exit_code=124`，执行后 `docker ps -a --filter label=atp.job_id=990041` 残留容器数为 `0`；
- 拉起 **2 个真实 `python -m app.workers.rq_worker --burst` 独立子进程** 并发消费同一队列（注入合法租约 + 重复合法投递 + 过期租约 `stale_claim`），3 线程并发 `_reserve_dispatch` 仅唯一领出 2 个并行节点，6 条入队作业中仅 2 条真正执行、4 条被围栏拦截，随后汇聚节点解锁完成，任务达终态 `completed` 且所有 Worker `attempt_no == 1`。

---

## 4. 前端类型、静态检查与单元测试实测

**执行命令**：
```sh
cd frontend && npm run typecheck && npm run lint && npm test
```

**实测输出**：
```text
> tsc -b --noEmit
> eslint src --max-warnings=0
> node --test

✔ OpenAPI 契约与前端生成类型文件存在且包含核心 V2 端点
✔ 按消息 ID 稳定归并历史页与新增实时消息（无重复、无覆盖）
✔ 请求归属令牌隔离 A->B 会话切换与迟到回调
✔ 严格区分 403/404 与瞬时网络/5xx 故障
✔ 按项目、作用域与会话隔离可恢复草稿
ℹ tests 5 / pass 5 / fail 0
```
