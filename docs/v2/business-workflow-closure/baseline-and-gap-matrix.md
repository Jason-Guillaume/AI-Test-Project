# 基线盘点与全平台业务缺口矩阵（B0–B9）

## 1. 仓库与环境基线记录

| 维度 | 实测基线记录 |
| --- | --- |
| 简报参考基线 | `9104b978b9882e52849402f093073f68b06c9eb8`（`rebuild/v2` / `feature/platform-usability-completeness`，2026-12-04 分层接口文档导入后） |
| 接手时 `rebuild/v2` 起点 | `4770439`（已含 6 笔 `feature/business-workflow-closure` 提交，覆盖 B0–B6 首轮前后端与 B7–B8 后端） |
| 本次交付 `HEAD` | `rebuild/v2`（详见 `implementation.md` 完整提交链；未合入 `main`，未触发自动部署） |
| 源码 Alembic Head | `add_business_workflow_closure`（单一 head，基于 `add_rag_ecosystem_cols`） |
| 本地 Docker 运行容器漂移 | `atp-v2-frontend` 构建于 `2026-12-03T07:41:49Z`（镜像 `sha256:1187083c2e...`，入口 `index-DI8oxhpZ.js`）；`atp-v2-backend` 构建于 `2026-12-03T08:04:15Z`（镜像 `sha256:0bcfe2b019...`） |
| 本地开发库 (`testplatform_v2`) 漂移 | `alembic_version = 0005_p9_rag_knowledge_pgvector`；核心表计数：`users=2, organizations=4, projects=4, test_suites=0, test_cases=0, test_plans=0, test_plan_items=0, test_runs=0, pipelines=0, knowledge_bases=1, knowledge_documents=1, audit_logs=29` |
| 前端最新构建产物 | Vite 8.3.8（`tsc -b && vite build` 耗时 ~0.87s，0 TypeScript 错误，0 ESLint 警告） |
| 审计界面漂移根因结论 | 源码自 `9104b97` 起已移除审计菜单并将 `/admin/audit-logs/*` 重定向至 `/admin/overview`；用户仍看到旧审计界面的根因是运行容器仍停留在 **2026-12-03** 旧镜像，而非源码未改。 |

## 2. 对既有 `docs/v2/platform-usability/` 声明的复核

- 既有 `docs/v2/platform-usability/` 的 `PASS` 仅覆盖静态交互可用性（如导入弹窗、场景保存），**不能证明完整业务流程闭环**。
- 实测盘点发现并补齐的关键真实缺口：
  1. **测试计划未在旧镜像彻底下线且缺迁移前只读导出脚本** → 已在源码彻底移除前后端计划入口与 Agent 计划工具，并新增 `scripts/export_legacy_test_plans.py`（只读快照、SHA-256 校验和与可选执行集映射预览）。
  2. **原生 XLSX 未保留需求/测试点便携业务键与缺失关联提示** → 已扩展 `native_workbook.py`、`export_service.py`、`import_validation_helpers.py`、`import_confirm_service.py` 与前端预览表，支持同项目便携键映射、缺失关联显式告警、审批态强重置为 `draft`。
  3. **`AutomationTestsPanel` 已编写但未挂载到任何路由页面**，`ExecutionRecordsPage` 仍使用简陋内联抽屉且保留「从套件与计划发起执行」过时文案 → 已升级 `ExecutionRecordsPage.tsx` 挂载 `CaseRunDrawer` 与「代码自动化资产」标签页。
  4. **B7 流水线前端仍使用顶栏下拉切换、`PipelineDagEditor` 独立选流水线、运行历史默认查全项目** → 已重构为服务端分页清单（`PipelineInventoryView` / `PipelineInventoryTable`）+ URL 驱动单 ID 详情页（`/workspace/pipelines/:pipelineId`）+ 归档/恢复/复制为禁用草稿生命周期闭环。
  5. **B8 管理后台概览仅有静态数字卡片，无 ECharts 趋势/状态分布/模型用量图表与可测量健康面板** → 已对接 `/api/v1/admin/platform-dashboard`，落地 `PlatformTrendCharts` 与 `PlatformHealthCard`。
  6. **用例库侧栏「执行集」列表长中文标题受操作按钮挤压呈单字竖排** → 实机截图检出并已用 `itemLayout="vertical"` 修复。
  7. **2 条旧配额拦截后端测试未随 `fd140be`（移除模型单价与配额拦截）同步** → 已更新断言以验证当前真实契约（并发用量记账、敏感凭据脱敏与检查点控制），拒绝跳过测试。

## 3. 路由 → API → 数据模型 → 用户动作全平台矩阵

| 区域 | 前端路由 | 核心后端 API | 核心数据模型 | 用户主动作与当前闭环状态 |
| --- | --- | --- | --- | --- |
| AI 工作台 | `/workspace/ai/new`, `/workspace/ai/workbench/:taskId`, `/workspace/ai/tasks`, `/workspace/ai/inbox` | `/projects/{pid}/superagent/*`, `/projects/{pid}/conversations/*`, `/projects/{pid}/knowledge/search` | `SuperAgentTask`, `AgentConversation`, `KnowledgeBase`, `KnowledgeDocument` | 自动知识检索设置（自动/指定/关闭）、空交集拒绝零 Embedding、寒暄跳过检索、服务端分页资产选择器（>40 可达）、审批闭环（已闭环） |
| 需求与测试点 | `/workspace/requirements` | `/projects/{pid}/test-requirements*`, `/projects/{pid}/test-points*` | `TestRequirement`, `TestPoint`, `TestCase` | 需求→用例直连、需求→测试点→用例、反查已关联用例与执行证据、一键跳转共用编辑器新建用例、拒绝矛盾归属（已闭环） |
| 测试用例库 | `/workspace/test-cases`（`/workspace/test-plans` 重定向至此） | `/projects/{pid}/test-suites*`, `/projects/{pid}/test-cases*`, `/projects/{pid}/execution-sets*`, `/projects/{pid}/case-runs*` | `TestSuite`, `TestCase`, `TestCaseRevision`, `TestExecutionSet`, `TestCaseExecutionLink` | 目录树与「包含子目录」透传、执行集多归属复用（不复制用例）、共用新建/编辑抽屉、无计划直接运行与手工登记、原生 XLSX 便携键导入导出（已闭环） |
| 接口管理与测试 | `/workspace/api-management`, `/workspace/api-testing` | `/projects/{pid}/apis*`, `/projects/{pid}/api-collections*` | `ApiCollection`, `ApiDefinition` | 保留 2026-12-04 多级分层接口导入、重复冲突、目录移动、调试与显式保存分离（已回归保护） |
| 业务场景 | `/workspace/scenarios` | `/projects/{pid}/scenarios*` | `BusinessScenario` | 版本化流编排、节点入参/提取/断言、直接执行与被用例类型化绑定引用（已闭环） |
| Web UI / 脚本 / 安全 | `/workspace/web-testing`, `/workspace/scripts`, `/workspace/security-testing` | `/projects/{pid}/web-tests*`, `/projects/{pid}/scripts*`, `/projects/{pid}/security*` | `WebTest`, `AutomationScript`, `AuthorizedTarget`, `SecurityScan` | 专业配置保留在对应模块；用例仅按类型化绑定引用，无执行器类型诚实标示为需专业执行器/未执行（已闭环） |
| 工具与资源 | `/workspace/data-factory`, `/workspace/mocking`, `/workspace/knowledge` | `/projects/{pid}/data-factory*`, `/projects/{pid}/mocks*`, `/projects/{pid}/knowledge*` | `DataTemplate`, `MockRule`, `KnowledgeBase`, `KnowledgeDocument` | 数据模板预览清理、Mock 规则 CRUD、知识库拖拽上传与索引状态独立展示（已回归） |
| 本地流水线 | `/workspace/pipelines`, `/workspace/pipelines/:pipelineId` | `/projects/{pid}/pipelines/inventory`, `/projects/{pid}/pipelines/{id}/{archive,restore,duplicate,publish,trigger}`, `/projects/{pid}/pipeline-runs` | `Pipeline`, `PipelineVersion`, `PipelineRun`, `NotificationChannel` | 服务端筛选分页清单、真实汇总卡片、归档/恢复/复制为禁用草稿、单 ID 详情与按 ID 隔离运行历史/调度/投递（已闭环） |
| 执行记录与报告缺陷 | `/workspace/execution-records`, `/workspace/defects`, `/workspace/reports`, `/workspace/recycle-bin` | `/projects/{pid}/test-runs*`, `/projects/{pid}/automation-tests*`, `/projects/{pid}/defects*`, `/projects/{pid}/reports*` | `Job`, `TestRun`, `TestResult`, `AutomationTest`, `AutomationIngestion`, `Defect`, `Report` | 统一不可变执行历史、历史计划运行只读查看、手工结果登记与一键提缺陷、代码优先 JUnit/Allure 导入与改名对账、报告分享与吊销（已闭环） |
| 平台管理后台 | `/admin/overview`, `/admin/{organizations,projects,users,permissions,models,teams,agents,skills,tools,mcp,settings}`（`/admin/audit-logs/*` 重定向至概览） | `/api/v1/admin/platform-dashboard`, `/api/v1/dashboard/overview`, `/healthz`, `/readyz` | `Organization`, `Project`, `User`, `ModelConfig`, `Job`, `AuditLog`（内部保留） | 真实 ECharts 按日趋势与状态分布、模型累计 Token 表、可测量运行健康（未知不伪装为 0）、无用户侧审计菜单与接口（已闭环） |
