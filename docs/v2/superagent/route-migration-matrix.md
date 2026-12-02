# 全量路由与设计资产映射矩阵（Route Migration Matrix）

## 本轮整改

新增 POST /projects/{project_id}/superagent/tasks/{task_id}/chat/stream 和 POST /projects/{project_id}/superagent/tasks/{task_id}/chat/{message_id}/confirm。已有 chat 和计划接口保持兼容。

> 说明：`docs/design/superagent/` 本地目录缺失（详见 [development-progress.md](./development-progress.md) §2），下表同时记录原规范 15 张内嵌参考图路径与本轮 P1 补齐的交互原型视图（`docs/v2/superagent/prototype/index.html#<view>`）及独立参考截图（`docs/v2/superagent/screenshots/reference/<name>.png`）。所有原有路由深链接均通过兼容路由或重定向保留。

## 1. 项目工作区导航与路由映射（`/workspace/*`）

| 导航分组 | 既有路由 | 目标路由 | 页面组件 / 复用模板 | 参考图（原始 / P1 补齐） | 原型视图 | 核心用户操作 | 对接核心 API | 所需角色 | 浏览器测试 ID |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **AI 工作台** | `/workspace/agent-workbench`（重定向兼容） | `/workspace/ai/new` | `SuperAgentHomePage`（任务发起模板） | 原始 `screens/home.png` | `#home` | 输入问题/任务、切换直聊/执行/先规划模式、选模板、挂载项目资产/知识库/历史任务、高级模型/预算设置 | `POST /projects/{pid}/superagent/tasks`, `GET /superagent/tasks` | `viewer`（直聊）/ `tester`（委派写任务） | `E2E-AI-HOME` |
| **AI 工作台** | `/workspace/agent-workbench` | `/workspace/ai/workbench/:taskId?` | `SuperAgentWorkbenchPage`（三栏可缩放模板） | 原始 `screens/workbench.png` + `plan.png` + `artifact.png` | `#workbench` / `#plan` / `#artifact` | 左侧切换任务、中栏持续与 Supervisor 对话与回复问题/审批、右栏切换执行/React Flow 计划/产物编辑器与 Diff/上下文/Trace；暂停/恢复/取消/重试 | `GET/POST /superagent/tasks/*`, `GET .../events/stream`, `POST .../plan`, `POST .../artifacts/*` | `viewer` / `tester` | `E2E-AI-WORKBENCH` |
| **AI 工作台** | 无 | `/workspace/ai/tasks` | `MyTasksPage`（资源列表模板） | 原始 `screens/tasks.png` | `#tasks` | 全部/我的/运行中/等待处理/已完成/失败/已取消/已归档筛选、搜索、查看 Worker/计划历史/用量/重试 | `GET /projects/{pid}/superagent/tasks`, `GET /projects/{pid}/jobs` | `viewer` / `tester` | `E2E-AI-TASKS` |
| **AI 工作台** | 无 | `/workspace/ai/inbox` | `HumanInboxPage`（人工介入模板） | 原始 `screens/inbox.png` | `#inbox` | 筛选待确认计划、待补充信息、高风险审批、待审产物草稿；提交输入、批准/拒绝（绑定版本）、跳回任务/编辑器 | `GET /projects/{pid}/superagent/inbox`, `POST .../respond`, `POST /agent-approvals/{id}/resume` | `tester` / `owner` | `E2E-AI-INBOX` |
| **项目概览** | `/workspace/overview` | `/workspace/overview` | `ProjectOverviewPage`（概览模板） | P1 `reference/overview.png` | `#overview` | 查看项目状态、关联资产数、活跃 AI 任务、待处理 Inbox 与最近执行记录并一键跳转 | `GET /projects/{pid}`, `GET /superagent/tasks`, `GET /test-runs` | `viewer` | `E2E-OVERVIEW` |
| **测试资产** | `/workspace/test-assets`（Tab） | `/workspace/requirements`（保留 `/workspace/test-assets` 兼容） | `RequirementsPointsPage`（目录树+表+详情） | P1 `reference/requirements.png`, `reference/test-points.png` | `#requirements` | 需求目录、导入/编辑需求、版本对比、批量操作、测试点生成与覆盖率检查、侧栏 AI 缺口分析 | `/test-requirements/*`, `/test-points/*`, `/test-coverage` | `viewer` / `tester` | `E2E-REQUIREMENTS` |
| **测试资产** | `/workspace/test-assets` | `/workspace/test-cases`（`/workspace/test-assets` 保留兼容） | `TestCasesPage`（目录树+可编辑表+共享编辑器+AI 侧栏） | 原始 `screens/cases.png` | `#cases` | 目录树、增删改复制、批量编辑删除、步骤排序、导入导出、版本 Diff/回滚、选中用例交由 AI 补齐/纠偏 | `/test-cases/*`, `/test-suites/tree`, `/generation-batches/*` | `viewer` / `tester` | `E2E-CASES` |
| **测试资产** | `/workspace/test-plans` | `/workspace/test-plans` | `TestPlansPage`（资源列表+执行详情） | P1 `reference/test-plans.png` | `#test-plans` | 套件/计划 CRUD、关联用例、配置环境与调度、执行与失败重跑、AI 风险范围建议 | `/test-suites/*`, `/test-plans/*` | `viewer` / `tester` | `E2E-PLANS` |
| **测试资产** | `/workspace/api-testing`（混合） | `/workspace/api-management` | `ApiManagementPage`（目录树+共享 API 编辑器+AI 侧栏） | 原始 `screens/api.png` | `#api` | 接口集合树、定义 CRUD、Schema/版本历史、OpenAPI/cURL 导入、查看关联用例 | `/api-collections/*`, `/apis/*` | `viewer` / `tester` | `E2E-API-MGMT` |
| **测试资产** | `/workspace/scenarios` | `/workspace/scenarios` | `ScenariosPage`（共享 React Flow 画布+属性面板） | 原始 `screens/scenario.png` | `#scenario` | 节点库拖拽/添加、变量提取/断言/异常分支、环路校验、单节点调试、运行与回写状态、AI 异常分支建议 | `/scenarios/*` | `viewer` / `tester` | `E2E-SCENARIO` |
| **自动化测试** | `/workspace/api-testing` | `/workspace/api-testing` | `ApiTestingPage`（请求/响应调试模板，共享编辑器） | 原始 `screens/api.png` | `#api` | 调试发送、Header/Query/Body/Auth/钩子/断言编辑、参数化/批量与契约测试、历史回溯、AI 用例与脚本建议 | `/apis/{id}/debug`, `/api-debug-histories`, `/apis/contract-test` | `viewer` / `tester` | `E2E-API-TEST` |
| **自动化测试** | `/workspace/web-testing` | `/workspace/web-testing` | `WebTestingPage`（页面对象+步骤编辑器+证据面板） | P1 `reference/web-testing.png` | `#web-testing` | 页面对象与定位器管理、加密登录态、步骤执行、Playwright 截图/Trace/日志诊断与 AI 定位修复 | `/web-pages/*`, `/web-auth-profiles/*`, `/web-testing/*` | `viewer` / `tester` / `owner` | `E2E-WEB` |
| **自动化测试** | `/workspace/scripts`（占位） | `/workspace/scripts` | `ScriptWorkspacePage`（多文件树+Monaco+Diff+AI 侧栏） | 原始 `screens/scripts.png` | `#scripts` | 文件树浏览、搜索、多标签编辑、重命名/删除、保存/版本/Diff/局部采纳/回滚、受控运行与日志报告 | `/local-projects/{id}/files/*`, `/local-projects/{id}/run-script` | `viewer` / `tester` | `E2E-SCRIPTS` |
| **自动化测试** | `/workspace/security-testing` | `/workspace/security-testing` | `SecurityTestingPage`（扫描配置+审批+发现证据） | P1 `reference/security-testing.png` | `#security-testing` | 授权目标/环境范围、主动扫描审批、执行与取消、发现证据审查、转缺陷草稿、AI 风险解释 | `/security-scans/*`, `/security-findings/*` | `viewer` / `tester` / `owner` | `E2E-SECURITY` |
| **测试工具与资源** | `/workspace/data-factory` | `/workspace/data-factory` | `DataFactoryPage`（模板配置+预览+数据池） | P1 `reference/data-factory.png` | `#data-factory` | 模板 CRUD、字段规则预览、批次生成、依赖与来源追踪、数据清理、数据库写入独立预览与授权 | `/data-templates/*`, `/data-pools/*`, `/data-factory/*` | `viewer` / `tester` / `owner` | `E2E-DATA` |
| **测试工具与资源** | `/workspace/mocking` | `/workspace/mocking` | `MockServicePage`（规则列表+编辑器+试跑+日志） | P1 `reference/mocking.png` | `#mocking` | 规则 CRUD、启停、规则 dry-run 试跑、延迟与故障配置、请求历史查看、可编辑 AI Mock 规则建议 | `/mock-rules/*`, `/mock-logs`, `/mock-scenarios/*` | `viewer` / `tester` | `E2E-MOCK` |
| **测试工具与资源** | `/workspace/knowledge` | `/workspace/knowledge` | `KnowledgeBasePage`（文档列表+混合检索调试） | 原始 `screens/knowledge.png` | `#knowledge` | 库管理、上传解析、切片与版本、重建索引、批量删恢复、向量/关键词/混合/Rerank 检索调试与引用到 AI | `/knowledge/bases/*`, `/knowledge/documents/*`, `/knowledge/search` | `viewer` / `tester` | `E2E-KNOWLEDGE` |
| **执行中心** | `/workspace/pipelines` | `/workspace/pipelines` | `LocalPipelinesPage`（DAG 编辑器+运行与实时日志） | P1 `reference/pipelines.png` | `#pipelines` | 流水线定义/发布/版本、环境与凭据绑定、本地 Runner 触发/暂停/取消/重跑、SSE 日志、AI 失败归因 | `/local-projects/*`, `/pipelines/*`, `/pipeline-runs/*` | `viewer` / `tester` / `owner` | `E2E-PIPELINES` |
| **执行中心** | `/workspace/execution-records` | `/workspace/execution-records` | `ExecutionRecordsPage`（执行时间线+结果详情） | 原始 `screens/runs.png` | `#runs` | 统一查看真实测试与流水线运行、结果明细、产物日志/截图/Trace、失败归类与委派根因分析 | `/test-runs/*`, `/jobs/*`, `/artifacts/*` | `viewer` / `tester` | `E2E-RUNS` |
| **质量管理** | `/workspace/defects` | `/workspace/defects` | `DefectsPage`（表格+详情抽屉+外部分享） | P1 `reference/defects.png` | `#defects` | 严重度/优先级/中文状态筛选、状态流转、关联用例与结果、附件评论、批量操作、外部飞书分享与回写审核 | `/defects/*`, `/defect-shares/*` | `viewer` / `tester` | `E2E-DEFECTS` |
| **质量管理** | `/workspace/reports` | `/workspace/reports` | `ReportsPage`（报表图表+失败聚类+分享） | 原始 `screens/runs.png` | `#runs` | 真实运行生成报告、趋势图表、失败聚类、生成缺陷草稿、受控公开分享、带鉴权 Allure 报告访问 | `/reports/*`, `/allure-reports/*` | `viewer` / `tester` | `E2E-REPORTS` |
| **项目设置** | `/admin/projects/*`（原仅管理员） | `/workspace/settings` | `ProjectSettingsPage`（Tab：成员/环境/凭据/授权目标/项目 AI 资源） | P1 `reference/project-settings.png` | `#project-settings` | 受权项目维护者（`owner`）无需平台管理员即可配置本项目成员、环境、凭据、授权目标及项目级 Teams/Agents/Skills/MCP | `/projects/{pid}/{members,environments,credentials,targets}`, `/projects/{pid}/{teams,agents,skills,mcp-servers}` | `viewer`（只读）/ `owner`（可写） | `E2E-PROJECT-SETTINGS` |
| **回收站** | `/workspace/recycle-bin` | `/workspace/recycle-bin` | `RecycleBinPage`（统一回收站+恢复冲突+永久清理审批） | P1 `reference/recycle-bin.png` | `#recycle-bin` | 按资源类型筛选、单/批量恢复（冲突改名或拒绝）、永久删除审批申请与项目 owner 审批、限制说明 | `/projects/{pid}/recycle-bin/*` | `viewer` / `tester` / `owner` | `E2E-RECYCLE-BIN` |

---

## 2. 独立系统管理后台导航与路由映射（`/admin/*`）

| 导航分组 | 既有路由 | 目标路由 | 页面组件 | 参考图（原始 / P1 补齐） | 原型视图 | 核心用户操作 | 所需角色 | 浏览器测试 ID |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **平台治理** | `/admin/overview` | `/admin/overview` | `AdminOverviewPage` | P1 `reference/admin-overview.png` | `#admin-overview` | 平台运行概览、组织/项目/模型/任务/调用指标 | `platform_admin` | `E2E-ADMIN-OVERVIEW` |
| **平台治理** | `/admin/users` | `/admin/users` | `UsersManagementPage` | P1 `reference/admin-users.png` | `#admin-users` | 用户列表、创建、启停、角色配置、重置密码 | `platform_admin` | `E2E-ADMIN-USERS` |
| **平台治理** | `/admin/organizations` | `/admin/organizations` | `OrganizationsManagementPage` | P1 `reference/admin-organizations.png` | `#admin-orgs` | 组织 CRUD、软删恢复、组织成员角色分配 | `platform_admin` | `E2E-ADMIN-ORGS` |
| **平台治理** | `/admin/projects`, `/admin/projects/:section` | `/admin/projects`, `/admin/projects/:section` | `ProjectsManagementPage`, `ProjectGovernancePage` | P1 `reference/admin-projects.png` | `#admin-projects` | 跨组织项目全生命周期、归档/恢复、成员/环境/凭据/目标集中治理 | `platform_admin` | `E2E-ADMIN-PROJECTS` |
| **平台治理** | `/admin/permissions` | `/admin/permissions` | `PermissionsAndTokensPage` | P1 `reference/admin-permissions.png` | `#admin-permissions` | 权限矩阵、API Token 签发吊销与凭据安全策略 | `platform_admin` | `E2E-ADMIN-PERMS` |
| **AI 能力中心** | 无 | `/admin/teams`（项目工作台维护者可经 `/workspace/settings?tab=teams`） | `TeamsManagementPage` | 原始 `screens/team.png` | `#team` | 团队拓扑预览、Supervisor/Planner/Worker 池/Reviewer 角色模型路由、预算/并发/返修上限、校验/复制/版本发布 | `platform_admin`（后台）/ `project_owner`（项目内） | `E2E-AI-TEAMS` |
| **AI 能力中心** | `/admin/agents` | `/admin/agents`（`?resource=<id>` 详情） | `AgentsManagementPage` | 原始 `screens/resources.png` + `agent.png` | `#resources` / `#agent` | 角色模板 CRUD、复制、启停、系统提示词、模型/Skill/Tool/MCP/知识库绑定、版本发布回滚、独立调试与运行记录 | `platform_admin` / `project_owner` | `E2E-AI-AGENTS` |
| **AI 能力中心** | `/admin/models` | `/admin/models`（`?resource=<id>` 详情） | `ModelsManagementPage` | 原始 `screens/resources.png` + P1 `reference/model-detail.png` | `#model-detail` | 供应商与模型 CRUD（Chat/Reasoning/Coding/LongContext/Multimodal/Embedding/Rerank/Review）、连通/工具/结构化探针、角色策略、降级、估算与真实成本 | `platform_admin` / `org_admin` | `E2E-AI-MODELS` |
| **AI 能力中心** | `/admin/skills` | `/admin/skills`（`?resource=<id>` 详情） | `SkillsManagementPage` | P1 `reference/skill-detail.png` | `#skill-detail` | 导入/创建、`SKILL.md` 编辑、文件树只读浏览、依赖/作用域预览、版本与绑定、启停、调试与执行记录 | `platform_admin` / `project_owner` | `E2E-AI-SKILLS` |
| **AI 能力中心** | `/admin/tools` | `/admin/tools`（`?resource=<id>` 详情） | `ToolsManagementPage` | P1 `reference/tool-detail.png` | `#tool-detail` | 分类、输入/输出 Schema、风险等级、权限与受控策略调整（内置实现只读）、调试与调用审计记录 | `platform_admin`（只读内置代码）/ `project_owner`（策略） | `E2E-AI-TOOLS` |
| **AI 能力中心** | `/admin/mcp` | `/admin/mcp`（`?resource=<id>` 详情） | `McpManagementPage` | P1 `reference/mcp-detail.png` | `#mcp-detail` | 协议/超时/凭据/绑定 CRUD、连接测试、工具/资源/提示发现、Schema 检查、授权调试、调用日志与命令/网络限制 | `platform_admin` / `project_owner` | `E2E-AI-MCP` |
| **系统治理** | `/admin/audit-logs` | `/admin/audit-logs` | `AuditLogsPage` | P1 `reference/admin-audit.png` | `#admin-audit` | 全链路操作审计、AI 角色/工具/MCP/审批关联 Trace 查询与脱敏核验 | `platform_admin` | `E2E-ADMIN-AUDIT` |
| **系统治理** | `/admin/settings` | `/admin/settings` | `SystemSettingsPage` | P1 `reference/admin-settings.png` | `#admin-settings` | 平台运行状态、安全红线开关、执行配额与默认并发策略 | `platform_admin` | `E2E-ADMIN-SETTINGS` |

## 3. 公开只读路由（无变化，全保留）

- `/login` → `LoginPage`
- `/share/defects/:token` → `PublicDefectSharePage`
- `/share/reports/:token` → `PublicReportSharePage`
- 深链接兼容重定向：`/workspace/agent-workbench` → `/workspace/ai/workbench`；`/workspace/test-assets` → 保留直达（自动引导至用例/需求视图）；`/` 与 `/dashboard` → `/workspace/overview`；`/projects` → `/admin/projects`。
