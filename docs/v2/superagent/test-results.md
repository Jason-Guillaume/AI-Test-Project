# SuperAgent 协作工作空间验收测试结果与实测证据（P7–P8）

## 本轮整改

本文为基线历史。新增整改测试、运行环境和浏览器截图另见 [整改测试记录](remediation-test-results.md)。

> **执行日期**：2026-12-02  
> **测试分支**：`feature/v2-superagent-workspace`  
> **隔离数据库**：PostgreSQL 16 (`pgvector/pgvector:0.8.0-pg16`, `127.0.0.1:5433/testplatform_v2_test`) + Redis 7 (`127.0.0.1:6380/1`)  
> **外部 LLM 凭据口径声明**：当前宿主机未提供 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` 等外部厂商凭据，因此全部 AI 执行链路采用显式标注 `provider="test_double"` 的受控测试双身及协议层受控故障注入验证，**未声称完成外部真实厂商模型联调**（详见第 5 节与 [known-issues.md](./known-issues.md)）。

---

## 1. 全量本地工程质量门禁结果（10/10 PASS）

执行命令：`cd frontend && npm run build && cd .. && python3 scripts/quality_gate.py`

| 序号 | 门禁项 | 实测结果 | 关键量化证据 |
| --- | --- | --- | --- |
| 0 | 前端 Vite 生产打包 | **PASS** | `4166 modules transformed`，`built in 861ms` |
| 1 | Ruff 静态检查与复杂度 | **PASS** | `All checks passed!`（全仓 C901 <= 15） |
| 2 | Import Linter 架构边界 | **PASS** | `Contracts: 3 kept, 0 broken.`（业务域零反向依赖 `agents`） |
| 3 | 前后端循环依赖检查 | **PASS** | 后端 15 模块 / 前端 130 节点，**0 循环依赖** |
| 4 | 命名、行数、函数长度与豁免校验 | **PASS** | 全仓零禁止路径段、零超行文件或函数 |
| 5 | 语法与失效导入检查 | **PASS** | 全仓库 Python 语法与导入零失效 |
| 6 | 禁止依赖与许可证台账 | **PASS** | 零 `langgraph*`/`jiwer`/`funasr`/外部 CI 依赖，39 项开源许可证合规 |
| 7 | 前后端 OpenAPI 契约一致性 | **PASS** | `frontend/openapi.json`（304 路径）与 `schema.d.ts` 完全同步 |
| 8 | 前端 TS / ESLint / 单元测试 | **PASS** | `tsc -b --noEmit` 0 errors，`eslint --max-warnings=0` 0 warnings，Vitest 全绿 |
| 9 | Alembic 升降级与空库初始化 | **PASS** | 单一 Head `add_superagent_workspace_tables`，85 张物理表与 ORM 100% 对齐，空库 `upgrade -> downgrade -> upgrade` 全通过 |
| 10 | 后端 pytest 全量回归 | **PASS** | **60 passed, 0 failed**（含既有 48 项全业务回归 + 12 项 SuperAgent 验收与安全测试） |

---

## 2. 7 条核心端到端验收旅程实测记录

自动化测试文件：[test_superagent_journeys.py](../../../backend/tests/test_superagent_journeys.py)、[test_superagent_scripts_rag_recovery.py](../../../backend/tests/test_superagent_scripts_rag_recovery.py)、[test_superagent_security_and_governance.py](../../../backend/tests/test_superagent_security_and_governance.py)。

| 旅程编号 | 测试函数 / 场景 | 执行主体与权限 | 关键输入与真实实体 ID | 核心实证断言 | 结果 |
| --- | --- | --- | --- | --- | --- |
| **旅程 1** | `test_journey_1_generate_review_partial_approve_cases_with_overlap` | `sa_tester_j1` (`tester`) | 接口 `POST /api/orders`、需求 `REQ-ORD-01`、知识文档、历史基准用例；3 节点 DAG（`api_branch`+`rag_branch` `work_delay_ms=180` -> `case_merge`） | `max(s1, s2) < min(e1, e2)` 真实并发重叠成立；Reviewer 产出 `passed` 复审报告；人工乐观锁修订后仅勾选子集第 1 条批准入库，二次重复提交返回 `idempotent_reused=True` 且原 ID 不变；正式库总数精确为 2 条；`/ai-traces` 返回 >=3 Worker 与 >=5 事件 | **PASS** |
| **旅程 2** | `test_journey_2_improve_selected_cases_context_and_concurrent_conflict` | `sa_tester_j2` (`tester`) | 选定用例 `test_case:1 (v1)` 经 `PageContext` 透传；AI 追加独立建议修订；人工并发 PATCH 升至 `v2` | 服务端二次鉴权锁定 `resolved_revisions["test_case:1"] == 1`；Diff 对比与选择性采纳生成新草稿修订；携带过时 `expected_version=1` 提交入库被 `409 TARGET_RESOURCE_CONFLICT` 拦截，人工抢先修订内容完好保留；确认 `v2` 后成功更新至 `v3` | **PASS** |
| **旅程 3** | `test_journey_3_resume_worker_after_human_input_while_sibling_runs` | `sa_tester_j3` (`tester`) | 3 节点：`independent_worker`、`rule_dependent_worker`（缺幂等窗口规则）、下游 `downstream_cases` | `independent_worker` 先行完成；仅 `rule_dependent_worker` 挂起 `waiting_input`；Inbox 持久化项正确记录 `continuing_nodes` 与 `blocked_nodes`；挂起期间 Supervisor `/chat` 实时响应；提交业务规则后受影响分支与下游自动完成 | **PASS** |
| **旅程 4** | `test_journey_4_recover_single_failed_worker_preserving_siblings` | `sa_tester_j4` (`tester`) | `healthy_branch` + `flaky_branch`（`simulate_model_error="rate_limit"`, `simulate_error_attempts=10`, `simulate_error_until_attempt=1`） | 首轮 `flaky_branch` 经真实错误分类重试/降级耗尽失败并落库 429 原因，`healthy_branch` 正常完成；单节点 `/workers/{id}/retry` 后仅 `flaky_branch` 递增至 `attempt_no >= 2` 完成，`healthy_branch` 的 `attempt_no` 与 `finished_at` 零变化 | **PASS** |
| **旅程 5** | `test_journey_5_script_workspace_edit_diff_save_and_real_run` | `sr_adm_j5` (`admin`) + `sr_tst_j5` (`tester`) | 授权临时仓 `tests/test_orders.py`（v1 -> v2）+ 越界 `../escape.py` / `.env` | 错误 SHA-256 返 `409`；正确哈希落盘；`/files/diff?rel_path=...` 返回 Unified Diff；`../escape.py` 与 `.env` 被 `400/403` 拦截；`/run-script` 执行真实 `pytest` 返回 `status="passed", exit_code=0`，落库关联 `run_id > 0`、`report_id > 0`、`log_artifact_id > 0` 与通过的 `TestResult` | **PASS** |
| **旅程 6** | `test_journey_6_knowledge_backed_plan_and_cross_project_rag_isolation` | `sr_tst_j6a`（仅属项目 A）+ `sr_adm_j6a`（项目 B 建密文档） | 项目 A 退款风控文档 vs 项目 B 绝密文档（含 `TOPSECRET_PROJECT_B_9981`） | `rag_lookup` 输出 `citations` 含项目 A 真实 `document_id` 与 `chunk_id`；结果集中项目 B `document_id` 出现 0 次，敏感特征串零泄漏 | **PASS** |
| **旅程 7** | `test_journey_7_sse_cursor_replay_and_restart_recovery_plus_concurrency_perf` | `sr_adm_j7` + `sr_tst_j7` | 3 并发节点事件流；模拟租约过期 2 条 `running` Worker（幂等 `True` vs 非幂等 `False`） | 中段游标 `after_id` 拉取尾部事件严格递增无重复；`/recover` 将幂等节点纳入 `recovered_worker_ids` 自动续跑，将非幂等节点纳入 `manual_retry_required` 显式报错 | **PASS** |

### 2.1 纵深安全、权限与业务治理附加测试实测

| 测试函数 | 验证内容 | 实测结论 |
| --- | --- | --- |
| `test_plan_validation_cycles_code_injection_and_tenant_isolation` | 有环 DAG 拒绝（422）、计划指令注入 `os.system` 拒绝（422）、递归角色 `recursive_supervisor` 拒绝（422）、`viewer` 允许 `direct` 禁止 `execute`（403）、跨租户访问任务与 Inbox 统一返 404 | **PASS** |
| `test_team_and_project_ai_lifecycle_for_project_maintainer` | 项目 `owner` 无需平台管理员即可完成 Team 创建/校验/复制/版本发布/修改/回滚/软删；`tester` 越权建团队 403；只读工具 `query_project` 调试 200，写工具 `create_test_case_draft` 调试 403 | **PASS** |
| `test_unified_recycle_bin_mock_dryrun_data_preview_and_prod_guard` | 软删接口返回 204 后同路径重建成功（部分唯一索引生效）且进入统一回收站；用例版本 Diff 返回 `changed_fields` 与单条软删；Mock 干跑试跑匹配且不污染命中日志；数据工厂模板预览返回 `samples` 且生产环境造数被 403 拦截 | **PASS** |
| `test_task_pause_resume_cancel_budget_and_event_redaction` | `cost_budget_usd` 超限触发 `BUDGET_EXCEEDED` 熔断阻止下游波次；内联密钥 `sk-proj-supersecret...` 经 `redaction.py` 脱敏在持久化事件中零明文残留；`plan_first` -> `/plan/confirm` -> `pause`/`resume`/`cancel` 全状态机通过 | **PASS** |
| `test_defect_share_items_writeback_and_report_share_deleted_guard` | 缺陷外链分享项 `/defect-shares/{id}/items` 可查，匿名反馈经状态流转后内部审核回写生效；JUnit 导入与报告分享 `/report-shares` 可查，软删报告后 Allure 接口返回 404 | **PASS** |

---

## 3. 并发 vs 串行性能基准实测数据

测量环境：隔离 PostgreSQL 16 + FastAPI TestClient + `ThreadPoolExecutor`，受控负载为 **3 个独立分析 Worker × `work_delay_ms=180ms`**（`test_double` + `skip_artifact=True`，预热 1 轮后各连续采样 **5 轮**）。

| 指标 | 并发模式 (`max_concurrency=3`) | 串行模式 (`max_concurrency=1`) | 对比结论 |
| --- | ---: | ---: | --- |
| 采样轮次 | 5 轮 | 5 轮 | 同环境同负载 |
| 端到端耗时最小值 | `316.0 ms` | `774.9 ms` | 并发快 `2.45x` |
| **端到端耗时中位数** | **`326.5 ms`** | **`794.5 ms`** | **实测端到端加速 `2.43x`** |
| 端到端耗时均值 / 最大值 | `336.8 ms` / `373.9 ms` | `795.5 ms` / `819.4 ms` | 波动收敛稳定 |
| **Worker 墙钟跨度中位数** | **`249.4 ms`** | **`713.8 ms`** | **Worker 执行跨度加速 `2.86x`（理论上限 `3.0x`）** |
| **三分支同时重叠时间窗中位数** | **`238.5 ms`** | **`0.0 ms`** | 确证真实并发重叠 |
| 单轮 SQL 执行数中位数 | `189` 条 | `201` 条 | 并发单波次较串行 3 波次减少 12 条调度查询 |
| 单轮 HTTP 请求数 | `2` 次（创建 + 终态查询） | `2` 次 | 口径一致 |

并发 5 轮原始端到端耗时（ms）：`[373.9, 342.2, 325.2, 316.0, 326.5]`；串行 5 轮原始端到端耗时（ms）：`[808.1, 794.5, 782.1, 774.9, 819.4]`。

---

## 4. 实机浏览器 Playwright 全链路验收与实景截图证据

运行方式：在隔离测试库 `testplatform_v2_test` 上启动实时源码后端 `uvicorn (:18099)` + Vite 前端 `(:5199)`，使用真实 Chromium Playwright 驱动全界面交互并采集实景 PNG 至 [screenshots/actual/](./screenshots/actual/)。

- **验收检查项**：**29 / 29 全部通过（100%）**
- **运行时错误**：`page_errors = 0`，`server_5xx = 0`
- **视口横向溢出**：`0` 处（全覆盖 `1440×900`、`1920×1080`、`2560×1440`、`1024×768`）
- **控制台清理**：修复全仓 29 处 AntD 5 `destroyOnClose -> destroyOnHidden`、`Table rowKey` 与 `ProjectOverviewPage` `Descriptions` 响应式列对齐，实测期间零运行时异常与零网络错误
- **核心交互验证**：真实表单登录 -> 顶部项目选择器从「用户中心隔离项目」切换至「订单与支付核心平台」 -> 工作台三栏并发监控 / `@xyflow/react` 计划 DAG 图 / 产物审核与 Diff / 执行 Trace / Supervisor 非阻塞追问 / 页面刷新游标续传恢复 -> Inbox 实机提交退款冷静期业务规则并观察任务 #2 自动恢复至「已完成」 -> 测试资产页打开右侧共享 `SuperAgentPanel` -> 多文件 Monaco 脚本工作区加载 `tests/test_order_flow.py` 并运行真实 `pytest`（返回 `2 passed in 0.06s`, 退出码 `0`, 直链 `执行记录 #1` 与 `测试报告 #1`） -> 全部业务与 AI 治理页面巡检 -> 暗色主题切换验证 -> 普通测试员访问 `/admin/audit` 被权限拦截且隐藏系统管理入口。

### 实机截图证据清单（共 32 张，全部存放在 `docs/v2/superagent/screenshots/actual/`）

| 编号 | 文件名 | 覆盖视图与验证维度 |
| --- | --- | --- |
| 01–03 | `01-login-1440.png`、`02-overview-1440.png`、`03-task-composer-1440.png` | 登录页、项目概览、SuperAgent 任务发起页（1440×900） |
| 04–07 | `04-workbench-execution-1440.png`、`05-workbench-plan-dag-1440.png`、`06-workbench-artifact-review-1440.png`、`07-workbench-trace-1440.png` | SuperAgent 三栏工作台：并发执行监控、React Flow 计划图、独立 Reviewer 报告与产物审核编辑器、全链路 Trace |
| 08–10 | `08-my-tasks-1440.png`、`09-human-inbox-1440.png`、`10-test-assets-superagent-panel-1440.png` | 我的任务中心、持久化人工介入收件箱、测试资产页 + 右侧共享 `SuperAgentPanel` |
| 11–19 | `11-script-workspace-run-1440.png`、`12-api-testing-1440.png`、`13-scenarios-1440.png`、`14-mock-service-1440.png`、`15-data-factory-1440.png`、`16-knowledge-base-1440.png`、`17-defects-1440.png`、`18-reports-1440.png`、`19-recycle-bin-1440.png` | 多文件 Monaco 脚本工作区（含真实 pytest 通过结果面板）、接口调试、业务场景、Mock 服务、数据工厂模板、知识库、缺陷管理、测试报告、统一回收站 |
| 20–26 | `20-project-settings-ai-trace-1440.png`、`21-admin-teams-1440.png`、`22-admin-agents-1440.png`、`23-admin-models-1440.png`、`24-admin-skills-1440.png`、`25-admin-tools-1440.png`、`26-admin-mcp-1440.png` | 项目设置 AI 观测 Trace 与 6 类 AI 能力治理中心全视图 |
| 27–28 | `27-workbench-dark-1440.png`、`28-script-workspace-dark-1440.png` | 暗色主题实机验证（工作台 + 脚本工作区，同步呈现任务 #2 经 Inbox 响应后恢复为已完成） |
| 29a–29c | `29-workbench-1920x1080.png`、`29-workbench-2560x1440.png`、`29-workbench-1024x768.png` | 宽屏与窄屏多分辨率零横向溢出实机验证 |
| 30 | `30-permission-denied-403-1440.png` | 普通测试员访问 `/admin/audit` 被路由守卫拦截且顶部栏隐藏平台管理入口 |

---

## 5. 验证过程中发现并根治的真实缺陷摘要

1. **测试夹具数据库死锁**：基线 `conftest.py` 执行 `TRUNCATE TABLE` 时偶发与 `execution_engine._pool` 死锁 -> 通过 `ExecutionEngine.wait_idle()` 与 `TaskOrchestrator.wait_all_idle()` 彻底根治。
2. **`api_definition` 草稿模板缺失触发意外返修**：`worker_helpers.py` 初版未覆盖 `api_definition`/`api_request` 模板，导致 `api_analyst` 产物缺少 `method`/`path` 触发 Reviewer 返修并覆盖首轮并发时间窗 -> 补齐 `_build_api_draft` 后并发重叠稳定达标。
3. **草稿入库更新既有资产触发 PostgreSQL `NotNullViolation`**：`artifact_committers.py` 构造 Update Schema 时显式传递 `None` 导致 `exclude_unset=True` 失效 -> 新增 `_pick_defined` 过滤器彻底修复全部 5 类资产更新入口。
4. **自由文本内联密钥未脱敏风险**：安全测试捕获 `backend/app/core/redaction.py` 仅对字典键名脱敏、未拦截字符串值内联的 `sk-...`/`Bearer ...`/`api_key=...` -> 新增 `redact_sensitive_text` 正则脱敏加固全平台审计与事件流。
5. **1024×768 窄屏顶部栏 34px 横向溢出与 AntD 5 废弃属性警告**：通过 `@media (max-width: 1180px)` 响应式收敛、`.atp-brand` 不折行以及全仓 29 处 `destroyOnClose -> destroyOnHidden` 升级彻底清零。
