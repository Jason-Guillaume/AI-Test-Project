# AI-Test V2 执行可信度与资产追溯验证报告（T01–T10）

- **验证分支**：`rebuild/v2`（最终代码基线 `add7ebc` + C7 深链修复）
- **验证环境**：macOS 本机隔离测试库 `postgresql+psycopg://atp_v2:***@127.0.0.1:5433/testplatform_v2_test`、本地 Redis `127.0.0.1:6380`、Allure CLI 2、Playwright Chromium（未触碰任何运行中容器及开发/生产库）
- **状态词表**：严格采用 `PASS` / `FAIL` / `BLOCKED` / `NOT TESTED` / `NOT APPLICABLE`

---

## 1. 本地质量门禁与构建总览

### 1.1 `python3 scripts/quality_gate.py`（最终全量 10/10）

| 序号 | 门禁项 | 状态 | 实测输出摘要 |
|---|---|---|---|
| 1 | Ruff 静态检查与复杂度（`C901 <= 15`） | `PASS` | `All checks passed!` |
| 2 | Import Linter 架构边界 | `PASS` | `Contracts: 3 kept, 0 broken.` |
| 3 | 前后端循环依赖检查 | `PASS` | 后端模块 15 个、前端节点 184 个，零环依赖 |
| 4 | 命名、行数、函数长度与豁免校验 | `PASS` | 零违禁命名、零超行文件/函数、豁免表校验通过 |
| 5 | 语法与失效导入检查 | `PASS` | 全仓库 Python 语法与导入检查通过 |
| 6 | 禁止依赖与许可证台账 | `PASS` | 无 LangGraph / AI 评测 / 外部 CI / 违禁协议代码 |
| 7 | 前后端 OpenAPI 契约一致性 | `PASS` | `frontend/openapi.json` 与后端实时 OpenAPI 100% 一致 |
| 8 | 前端 TS / ESLint / 单元测试 | `PASS` | `tsc -b --noEmit` + ESLint + Vitest 全通过 |
| 9 | Alembic 升降级与空库初始化 | `PASS` | 单一 head `add_execution_integrity`、空库初始化与升降级往返通过 |
| 10 | 后端 pytest 全量回归 | `PASS` | **`162 passed, 0 failed`**（`4 warnings`，耗时 `574.26s` / `09:34`） |

### 1.2 前端生产构建
- **命令**：`cd frontend && npm run build`
- **结果**：`PASS`（`tsc -b && vite build`，4229 modules transformed，耗时 `1.01s`，零报错）

---

## 2. T01–T10 验收矩阵实测明细

| 编号 | 验收主题 | 验证命令 / 实测证据 | 结果 | 说明 |
|---|---|---|---|---|
| **T01** | C0 证据策略与聚合裁决 | `pytest -q tests/test_evidence_verdicts.py`（3 passed） | `PASS` | 覆盖 `partial` 防误判、必选/替代策略、过时版本降级、矛盾保留、历史无角色标 `historical_unverified`、修改绑定不篡改历史 |
| **T02** | C1 不可变清单、摘要防漂移、作用域幂等与 Worker 围栏 | `pytest -q tests/test_immutable_execution_intent.py`（3 passed） | `PASS` | 预览后漂移返回 `409 PREVIEW_STALE_CONFLICT` + `fresh_preview`；同幂等键改载荷返回 `409 IDEMPOTENCY_KEY_CONFLICT`；Worker 严格按冻结快照执行并拦截请求前已归档/删改目标 |
| **T03** | C2 手工步骤快照校验、草稿/终态、授权修订、附件与并发原子完结 | `pytest -q tests/test_manual_integrity_and_concurrency.py`（4 passed） | `PASS` | 含真实 PostgreSQL 6 线程 `threading.Barrier` 并发完结 + 提交竞态，断言零 500 且仅产生 **1 份**活跃 `case_run` `Report`；验证步骤越界/重复/必选失败拦截、草稿不计最终态、已完成运行 `POST .../amend` 不可变修订与受控附件上传 |
| **T04** | C3 专业执行器（Web UI / 安全扫描 / 本地流水线）证据适配 | `pytest -q tests/test_professional_executor_evidence.py`（3 passed） | `PASS` | 真实 Playwright Web UI 通过/失败与失败截图/Trace `artifact_ids`；真实安全扫描 0 发现与本地流水线 exit 0 均封顶 `partial` 绝不自动通过业务用例；跨项目与 viewer 权限拒绝 |
| **T05** | C4 Allure/JUnit 双流对账与资产同步隔离 | `pytest -q tests/test_allure_junit_reconciliation.py tests/test_code_first_ingestion.py`（5 passed） | `PASS` | 真实 `pytest --junitxml --alluredir` 双流保留 Allure `case_key`、1 逻辑/1 尝试零双计且生成真实 Allure 2 报告；2000 逻辑 / 2200 尝试双格式回归；分片隔离、状态冲突标 `reconciliation_conflict`、畸形 XML/JSON 容错及 `begin_nested()` 异常隔离 |
| **T06** | C5 稳定自动化身份、并发摄入与遗留归并 | `pytest -q tests/test_stable_automation_identity.py`（4 passed） | `PASS` | 同仓 smoke/full 共享 `repo:<id>` 1 资产 2 运行；异仓同名保持 2 资产；真实 PostgreSQL 4 线程 `threading.Barrier` 并发相同上传零 500、仅 1 条台账与 1 次运行；同标识改载荷 `409` 与 `allow_amendment=true` 修订；重复 `external_id`/`TC-{id}` 歧义/归档入 `unresolved`；遗留 `pipeline:<id>` 干跑与事务归并零历史丢失 |
| **T07** | C6 当前版本覆盖率（零分母 N/A）、环境隔离、归档生命周期、双模式重跑与 XLSX 键校验 | `pytest -q tests/test_current_coverage_and_lifecycle.py tests/test_business_scenarios.py tests/test_test_management_assets.py tests/test_workflow_closure_export_and_mapping.py`（全通过） | `PASS` | 零分母返回 `null`（UI 显示 `N/A`）；V1→V2 降级 `needs_reverification`；`test` 与 `preprod` 环境严格隔离；归档拦截与恢复不自动触发；`original_manifest` 锁原版本快照 vs `current_version` 同步最新版本；XLSX 冲突需求键显式警告且保留步骤 |
| **T08** | 历史功能非回归与跨切面合规 | 全量 `162 passed` + `git show --stat fd140be` + `test_agent_knowledge_scope.py` | `PASS` | 确认未恢复测试计划/审计 UI、未恢复模型单价或 Token 配额拦截、RAG 权限交集与关闭态拒绝保持生效、101/2000 分页与 ECharts 实数看板零回归 |
| **T09** | 迁移矩阵与安全/可靠性检查 | `verify_migration_matrix.py` + 全量安全/权限测试 | `PASS` | 空库→head、B0 head 含 6 张核心表 SHA-256 一致升级、`downgrade -1`→`upgrade head`、Pre-B0 (`add_rag_ecosystem_cols`)→head 全部 `PASS`；跨项目权限、路径遍历、公式注入、解析限额、有界超时与脱敏日志保持通过 |
| **T10-Chromium** | 真实浏览器端到端验收（Chromium） | `run_browser_acceptance.py`（生产构建 `dist` + 隔离后端/库） | `PASS` | 覆盖 1440×900 亮色与 1024×768 深色主题（`scrollWidth=1024 == clientWidth=1024` 零横向溢出）、真实表单登录、真实受控附件上传与 9 个核心场景；**0 console errors、0 page errors、0 HTTP 5xx** |
| **T10-Firefox/WebKit** | 跨浏览器验收（Firefox / WebKit） | 本机 `~/Library/Caches/ms-playwright/` 盘点 | `NOT TESTED` | 本机未预装 Firefox / WebKit 浏览器二进制，已列入 `server-acceptance.md`（SA-05）待补验 |
| **External-SA** | 真实服务器外部集成（Codeup / 飞书 / 生产快照 / 多容器 RQ） | 见 `server-acceptance.md` | `NOT TESTED` | 严禁触碰线上凭据与外部服务，已明确划入服务端验收清单 |

---

## 3. T10 实景浏览器验收截图索引

全部截图位于 `docs/v2/execution-integrity/screenshots/`，均由真实 Playwright Chromium 渲染生产构建 `frontend/dist` 采集：

1. `01-requirements-coverage-current.png` — 需求与测试点页：分离展示设计覆盖、执行覆盖、当前版本验证通过率、`1 条用例需重新验证` 告警、环境筛选与关联用例直达链接。
2. `02-case-links-capability-and-required.png` — 用例详情「执行绑定」：直接执行 / 专业执行器能力标签、完整/部分覆盖、必选/替代策略开关与直达操作。
3. `03-case-evidence-verdict-history.png` — 用例详情「执行历史」：`TC-PAY-001 v2` 推导状态 `需重新验证` + `需人工复核`，清晰解释 V1 证据过时并保留 V1 历史行。
4. `04-immutable-preview-manifest-digest.png` — 不可变执行预览弹窗：展示 `清单摘要 5f28f7028780`、未选环境阻断确认与自动/代码证据目标分流。
5. `05-manual-step-snapshot-and-attachment.png` — 手工结果登记弹窗：不可变步骤快照（v1）、必选步骤进度、草稿/最终提交与浏览器实传附件 `evidence_proof.png` 成功回显。
6. `06-case-run-drawer-rerun-modes.png` — 运行详情抽屉：运行锁定态（版本 v2）、失败提缺陷与双模式重跑下拉菜单（原不可变清单 vs 当前最新版本）。
7. `07-automation-assets-identity.png` — 执行记录「代码自动化资产」：稳定 `repo:pay-core` 来源、最近运行 `#4` 直达与映射审核状态（待审核部分 / 标签未匹配 / 独立资产）。
8. `08-automation-reconcile-modal.png` — 代码自动化对账与标签审核弹窗：待审核 `partial` 标签绑定批量提升、遗留流水线资产干跑归并与待处理 `case_key` 队列。
9. `09-dark-1024-responsive.png` — 1024×768 视口 + 深色主题响应式验收（零横向溢出、元素清晰可读）。
