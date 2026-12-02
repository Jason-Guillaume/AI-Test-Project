# SuperAgent 协作工作空间全栈测试与验收计划（P7–P8）

> 本文定义 AI-Test-Project V2 SuperAgent 工作空间升级的完整验证策略，覆盖单元测试、集成测试、并发调度测试、断线与重启恢复测试、纵深安全与权限隔离测试、7 条端到端业务验收旅程、性能对比基准以及真实浏览器 Playwright 端到端验收。所有测试均针对隔离测试库 `testplatform_v2_test`（PostgreSQL 16 + pgvector）与真实本地 FastAPI/React 进程运行，严禁使用虚假成功或绕过真实业务服务。

---

## 1. 测试分层与覆盖矩阵

| 测试层级 | 验证目标 | 自动化载体 / 工具 | 通过门禁 |
| --- | --- | --- | --- |
| **L1 静态治理与架构门禁** | Ruff 规范/圈复杂度(<=15)、Import Linter 模块边界、前后端零循环依赖、文件命名/行数/函数长度、违禁依赖与许可证台账、OpenAPI 契约同步 | `python3 scripts/quality_gate.py`（检查项 1–7） | 7/7 全部 PASS，0 warnings |
| **L2 数据库与迁移往返** | Alembic 单一 Head、空库 `upgrade head`、表结构与 SQLAlchemy ORM 100% 对齐、`downgrade` + 再 `upgrade` 可逆 | `quality_gate.py` 第 9 项 + `test_foundation_auth.py` | 85 张物理表与 ORM 完全一致，升降级零错误 |
| **L3 前端类型、规范、单测与打包** | Strict TS 编译、ESLint 零警告、Vitest 单元测、Vite 生产打包 | `npm run typecheck && npm run lint && npm test && npm run build` | 0 errors、0 warnings、chunk 正常产出 |
| **L4 后端全量业务回归** | 既有认证/组织/项目/RBAC/测试管理/接口/场景/Mock/数据工厂/知识库/缺陷/报告/本地流水线/回收站 + 新建 SuperAgent 运行时 | `backend/.venv/bin/pytest -q`（60 项集成测试） | 60 passed, 0 failed |
| **L5 7 条验收旅程集成测试** | 覆盖全部 7 条核心人机协同与恢复链路 | `backend/tests/test_superagent_journeys.py`、`test_superagent_scripts_rag_recovery.py` | 7/7 全绿，断言真实并发重叠/409 冲突/幂等入库/引用溯源 |
| **L6 纵深安全、权限与并发防重放** | DAG 环路与代码注入拒绝、单层角色白名单、跨租户 404、`viewer`/`tester`/`owner`/`admin` 权限矩阵、预算超限熔断、敏感密钥事件脱敏、统一回收站与生产环境拦截、缺陷/报告共享守卫 | `backend/tests/test_superagent_security_and_governance.py` + `test_rbac_isolation.py` | 100% 拦截预期状态码（400/403/404/409/422），零明文密钥落盘 |
| **L7 并发 vs 串行性能基准** | 相同 3 节点工作负载下并发 3 槽 vs 串行 1 槽真实耗时、三分支重叠时间窗、SQL 执行数与 HTTP 请求数对比 | `scratch/perf_benchmark.py`（5 轮预热后采样） | 并发稳定显著快于串行（>2.0x）且产生真实三方重叠窗口 |
| **L8 实机 Playwright 浏览器端到端验收** | 真实 uvicorn + Vite + Chromium 全路由与交互（登录、项目切换、工作台 5 Tab/对话/刷新恢复、Inbox 规则提交、侧栏上下文、Monaco 编辑保存与真实 pytest 运行、业务工作区、AI 治理中心、暗色主题、403 拒绝态、4 种视口宽度） | `scratch/live_playwright_acceptance.py` | 29/29 checks PASS、0 `pageerror`、0 `5xx`、0 视口横向溢出、32 张实机 PNG 归档 |

---

## 2. 7 条端到端验收旅程设计

1. **旅程 1（并发用例生成、复审、人工编辑与子集幂等入库）**：
   - 输入：真实接口定义、测试需求、知识库规范文档、历史基准用例；3 节点 DAG（`api_branch`、`rag_branch` 并发，汇总至 `case_merge`）。
   - 验证点：独立分支 `started_at`/`finished_at` 真实时间窗重叠；产出结构化 `test_case` 草稿并经独立 Reviewer 复审；人工乐观锁编辑后仅勾选中子集批准入库，二次重复提交命中幂等去重不产生重复用例；全链路 `/ai-traces` 完整可查。
2. **旅程 2（页面上下文改进选定用例、独立建议与并发 409 防覆盖）**：
   - 输入：测试资产页携带 `PageContext`（选中真实 `test_case` 及其版本号）发起任务；AI 追加独立建议修订；人工抢先并发编辑原用例使版本号 +1。
   - 验证点：服务端二次鉴权并记录 `resolved_revisions["test_case:{id}"]`；Diff 对比与选择性采纳生成新修订不覆写原稿；携带旧版本号批准入库被 `409 TARGET_RESOURCE_CONFLICT` 拦截且保留人工修改；基于最新版本号确认后成功更新原用例。
3. **旅程 3（缺失业务规则局部挂起与非阻塞恢复）**：
   - 输入：独立兄弟分支 `independent_worker` + 缺规则分支 `rule_dependent_worker` + 下游 `downstream_cases`。
   - 验证点：仅受影响分支进入 `waiting_input` 并生成持久化 `missing_input` Inbox 请求（标注 `continuing_nodes` 与 `blocked_nodes`），独立分支正常完成且 Supervisor 对话持续响应；提交业务规则后受影响分支与下游自动恢复完成。
4. **旅程 4（受控模型故障分类、降级重试与单节点隔离恢复）**：
   - 输入：健康分支 `healthy_branch` + 受控故障注入分支 `flaky_branch`（`simulate_model_error="rate_limit"`, `simulate_error_attempts=10`, `simulate_error_until_attempt=1`）。
   - 验证点：触发真实 `classify_model_error` 重试与降级事件并标记分支失败（含真实 `429`/重试原因），健康分支不受影响完成；定向单节点重试后 `flaky_branch` 在 `attempt_no >= 2` 成功，`healthy_branch` 的 `attempt_no` 与 `finished_at` 保持不变。
5. **旅程 5（多文件 Monaco 脚本工作区编辑、安全拦截与真实 pytest 执行）**：
   - 输入：授权临时本地项目目录、多版本 Python pytest 脚本、非法越界路径 `../escape.py` 与 `.env`。
   - 验证点：乐观锁 `expected_sha256` 冲突返回 `409`、正确哈希原子落盘、文件树与 Unified Diff 正确返回、路径穿越与敏感文件写入被拒绝；点击/调用运行脚本执行真实 `pytest` 子进程，返回 `exit_code=0` 并关联落库至 `Job`、`TestRun`、`TestResult`、`Artifact` 与 `Report`。
6. **旅程 6（知识库驱动测试计划与跨项目 RAG 零泄漏隔离）**：
   - 输入：项目 A 授权知识文档（退款风控规则）与项目 B 不可访问绝密文档（含特征串 `TOPSECRET_PROJECT_B_9981`）。
   - 验证点：检索引用精确命中项目 A 真实 `document_id` 与 `chunk_id`，绝不包含项目 B 文档 ID 或任何片段内容。
7. **旅程 7（持久化 SSE 游标续传与服务重启恢复）**：
   - 输入：多分支并发任务产生持久化事件流；模拟服务中断遗留两条租约过期 `running` Worker（一条 `is_idempotent=True`，一条 `is_idempotent=False`）。
   - 验证点：按中段游标 `after_id` 续拉事件严格递增无重复；调用 `/recover` 后幂等节点自动重入队恢复，非幂等节点显式报错标记人工安全重试绝不盲目重复执行外部副作用。

---

## 3. 测试环境与验证口径边界

- **隔离数据库**：`postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test`（严禁连接生产库或旧库 `testplatform_dev`）。
- **外部模型凭据边界**：宿主机环境未注入真实外部大模型凭据（`OPENAI_API_KEY` / `ANTHROPIC_API_KEY` 等）。模型调度、错误分类、重试降级、Token/成本拆分与独立 Reviewer 复审均使用显式标记 `provider="test_double"` 的受控双身与协议层故障注入执行验证；外部真实厂商连通探针与真实 Token 账单对账列为凭据缺失验证缺口，在 `test-results.md` 与 `known-issues.md` 中如实披露。
