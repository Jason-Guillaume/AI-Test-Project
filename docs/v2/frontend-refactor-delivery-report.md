# AI-Test-Project 全平台前端架构与用户体验重构交付报告

- **重构分支**：`refactor/frontend`（基于 `rebuild/v2` `229d859` 独立 Worktree `/Users/a1/Desktop/ai-test-project-frontend`）
- **边界遵守**：仅重构 `frontend/` 与重构交付文档，未修改任何后端业务代码，未手工修改 OpenAPI 自动生成的 `frontend/src/api/schema.d.ts`。
- **冻结与移除项**：本轮冻结 AI 评测与 ASR 评测（已隐藏所有前端入口与路由）；移除外部 CI 连接、Jenkins、Dagu、云效相关页面；不引入 LangGraph。

---

## 一、前端架构与设计规范

### 1.1 领域驱动目录结构

彻底废除旧版阶段编号（`p2p3.ts`、`p4p5.ts`）与过度聚合单页（`AiCenter`、`Toolbox`、`Automation`），改为按真实业务域拆分的清晰结构：

```text
frontend/src/
  app/
    designTokens.ts             # 全平台统一设计 Token 与 Ant Design 5 主题配置
    queryClient.ts              # 统一 TanStack QueryClient 配置
  api/
    schema.d.ts                 # openapi-typescript 自动生成类型（严禁手工修改）
    contract.test.mjs           # OpenAPI 契约存在性与核心端点单元测试
  shared/
    api/
      httpClient.ts             # 统一 Axios 客户端、Bearer Token、401 登出与 SSE 流式封装
      queryKeys.ts              # 全平台统一 Query Key 工厂
      types.ts                  # 基于 schema.d.ts 的只读强类型别名
    auth/
      AuthContext.tsx           # 认证上下文
      RouteGuards.tsx           # RequireAuth / RequireAdmin 路由守卫
    workspace/
      WorkspaceContext.tsx      # 持久化组织/项目上下文与切换缓存失效
    lib/
      formatters.ts             # 时间、耗时、字节大小、安全 JSON 序列化工具
    components/                 # 共享企业级 UI 组件库
    layouts/
      WorkspaceLayout.tsx       # 空间 1：普通项目工作台 (/workspace/*)
      AdminLayout.tsx           # 空间 2：系统管理后台 (/admin/*)
  domains/
    auth/                       # 登录与注册
    dashboard/                  # 项目概览
    projects/                   # 项目配置（环境/凭据/授权目标/成员）
    test-management/            # 测试资产、测试套件与计划
    api-testing/                # 接口测试工作台
    scenarios/                  # 业务场景可视化编排（React Flow）
    web-testing/                # UI 自动化
    data-factory/               # 数据工厂
    mocking/                    # Mock 服务
    security-testing/           # 安全测试
    pipelines/                  # 原生本地流水线（React Flow DAG + Monaco YAML + 只读日志）
    defects/                    # 缺陷管理与公开分享
    reports/                    # 报告中心（ECharts 趋势 + 公开分享）
    knowledge/                  # RAG 知识库与混合检索调试
    recycle-bin/                # 统一回收站与恢复确认
    agent-workbench/            # Agent 工作台（SSE + 工具时间线 + 审批卡片）
    admin-system/               # 用户、组织、权限与令牌、审计日志、系统配置
    admin-ai/                   # ARTEX 风格 AI 治理（模型/Agent/Skill/Tool/MCP）
```

### 1.2 统一设计规范（Design Tokens）

- **色彩体系**：主色 `#1D4ED8`（企业专业蓝），管理后台顶栏 `#0F172A`（深石板灰区分空间边界），页面底色 `#F5F7FA`，容器表面 `#FFFFFF`，边框 `#E2E8F0`。
- **排版与密度**：`13px` 基础字号，`32px` 紧凑控件高度，`6px/8px` 克制圆角，拒绝无意义渐变与过度留白。
- **交互约束**：所有主操作按钮统一位于 `PageHeader` 右侧，列表筛选统一位于 `.atp-toolbar`，复杂详情统一使用 `Drawer`，避免大型多层嵌套弹窗。

---

## 二、共享组件使用说明

| 组件 | 路径 | 依赖开源库 | 职责与用法 |
| --- | --- | --- | --- |
| `PageHeader` | `src/shared/components/PageHeader.tsx` | Ant Design 5 | 统一页面标题、说明、上下文标签与右侧操作区 |
| `StatusTag` / `MethodTag` | `src/shared/components/StatusTag.tsx` | Ant Design 5 | 统一 HTTP 方法与审批/执行/缺陷/优先级语义色彩 |
| `StateViews` | `src/shared/components/StateViews.tsx` | Ant Design 5 | 统一 `LoadingState`、`ErrorState`、`EmptyState`、`ProjectRequiredState` |
| `CodeEditor` | `src/shared/components/CodeEditor.tsx` | `@monaco-editor/react` | JSON/YAML 语法高亮、一键格式化、一键复制与错误提示 |
| `EChartBox` | `src/shared/components/EChartBox.tsx` | `echarts` | 响应式图表容器，内置 `ResizeObserver` 自动自适应 |
| `MarkdownViewer` | `src/shared/components/MarkdownViewer.tsx` | `react-markdown`, `remark-gfm` | 安全渲染 Agent 回复、Skill 规范与知识切片 |
| `LogViewer` | `src/shared/components/LogViewer.tsx` | 原创只读组件 | 关键字检索、级别过滤、行号与复制（严格只读，禁止宿主机交互 Shell） |
| `AiAssetCatalogView` | `src/domains/admin-ai/components/AiAssetCatalogView.tsx` | Ant Design 5 | ARTEX 风格卡片/列表双视图切换、搜索筛选、批量选择与详情抽屉（原创实现，无 AGPL 复制） |
| `SortableStepsEditor` | `src/domains/test-management/components/SortableStepsEditor.tsx` | `@dnd-kit/core`, `@dnd-kit/sortable` | 测试用例步骤拖拽排序、预期结果与 `${data.*}` 数据引用编辑 |
| `ScenarioFlowCanvas` | `src/domains/scenarios/components/ScenarioFlowCanvas.tsx` | `@xyflow/react` | 业务场景可视化流程编排、环路依赖检查、参数映射与条件分支 |
| `PipelineDagEditor` | `src/domains/pipelines/components/PipelineDagEditor.tsx` | `@xyflow/react`, Monaco | 本地流水线 DAG 可视化编排与 YAML 配置编辑 |

---

## 三、全平台页面清单（29 条路由：16 工作台 + 10 管理后台 + 3 认证/分享）

### 空间 1：普通项目工作台（`/workspace/*`）
1. `/workspace/overview` — `ProjectOverviewPage`（KPI 指标、ECharts 质量趋势、近期测试运行）
2. `/workspace/projects` — `ProjectsPage`（项目 CRUD、归档、`ProjectConfigDrawer` 管理环境/加密凭据/授权目标/成员）
3. `/workspace/test-assets` — `TestAssetsPage`（套件树、用例列表、拖拽步骤编辑、断言/数据、版本对比、审核、批量操作、Excel 导入导出、AI 草稿闭环）
4. `/workspace/test-plans` — `TestPlansPage`（测试计划、套件执行、JUnit XML 导入、运行明细抽屉）
5. `/workspace/api-testing` — `ApiTestingPage`（接口目录、多环境请求/响应工作台、Monaco JSON/YAML、cURL 导出、OpenAPI/cURL/Postman/Bruno 导入、调试历史）
6. `/workspace/scenarios` — `ScenariosPage`（React Flow 可视化流程编排、依赖环路校验、参数映射、条件分支、执行回显）
7. `/workspace/web-testing` — `WebTestingPage`（页面对象、加密登录态档案、受控 Playwright 步骤执行）
8. `/workspace/data-factory` — `DataFactoryPage`（规则配置与生成预览、JSON 导出、数据模板、数据池生成与清理）
9. `/workspace/mocking` — `MockServicePage`（Mock 规则 CRUD、Monaco 响应体、启停切换、命中日志）
10. `/workspace/security-testing` — `SecurityTestingPage`（授权目标扫描配置、触发扫描、安全发现研判抽屉）
11. `/workspace/pipelines` — `LocalPipelinesPage`（本地工作区、本地流水线列表、React Flow DAG + Monaco YAML、运行历史、只读日志查看器、任务取消/重跑、制品下载与 Allure 入口）
12. `/workspace/defects` — `DefectsPage`（缺陷列表、详情抽屉、中文状态流转、评论、批量删除、Excel 导出、公开分享批次）
13. `/workspace/reports` — `ReportsPage`（ECharts 通过率与失败数双轴趋势、报告列表、失败用例下钻、Allure 入口、公开分享）
14. `/workspace/knowledge` — `KnowledgeBasePage`（文档录入/上传、解析索引状态、向量+关键词混合检索调试）
15. `/workspace/agent-workbench` — `AgentWorkbenchPage`（多会话、真实 SSE 流式对话、工具调用时间线、高风险人工审批卡片、Skill 挂载、SSE 事件轨迹）
16. `/workspace/recycle-bin` — `RecycleBinPage`（统一回收站：已归档用例、已删除缺陷、已归档项目二次确认恢复）

### 空间 2：系统管理后台（`/admin/*`，`RequireAdmin` 强守卫）
17. `/admin/users` — `UsersManagementPage`（用户 CRUD、状态启停、管理员赋权、重置密码）
18. `/admin/organizations` — `OrganizationsManagementPage`（组织 CRUD、成员角色管理抽屉）
19. `/admin/permissions` — `PermissionsAndTokensPage`（RBAC 权限模型说明 + API 访问令牌签发/吊销）
20. `/admin/models` — `ModelsManagementPage`（ARTEX 风格卡片/列表、LLM 新增、连通性测试、详情抽屉）
21. `/admin/agents` — `AgentsManagementPage`（ARTEX 风格卡片/列表、工具/技能权限与预算详情抽屉）
22. `/admin/skills` — `SkillsManagementPage`（ARTEX 风格卡片/列表、一键导入本地 Skills、Markdown 规范详情）
23. `/admin/tools` — `ToolsManagementPage`（ARTEX 风格卡片/列表、风险分级、JSON Schema 参数详情）
24. `/admin/mcp` — `McpManagementPage`（ARTEX 风格卡片/列表、MCP Server 注册、远程工具发现与详情）
25. `/admin/audit-logs` — `AuditLogsPage`（操作审计检索与请求详情抽屉）
26. `/admin/settings` — `SystemSettingsPage`（后端 `/healthz` 实时探针与 V2 安全架构合规基线）

### 认证与免登录公开分享
27. `/login` — `LoginPage`
28. `/share/defects/:token` — `PublicDefectSharePage`
29. `/share/reports/:token` — `PublicReportSharePage`

---

## 四、真实静态检查、构建与 Playwright 端到端验收结果

| 验收项 | 实际执行命令 | 实测结果 |
| --- | --- | --- |
| TypeScript 严格检查 | `npm run typecheck` (`tsc -b --noEmit`) | **通过（0 错误）** |
| ESLint 零告警检查 | `npm run lint` (`eslint src --max-warnings=0`) | **通过（0 错误，0 警告）** |
| OpenAPI 契约单测 | `npm test` (`node --test`) | **通过（1 passed / 0 failed）** |
| Vite 生产分包构建 | `npm run build` (`tsc -b && vite build`) | **通过（1.82s，全路由按需懒加载分包）** |
| Playwright 真实后端全量 E2E | `E2E_BASE_URL=http://127.0.0.1:5185 npx playwright test e2e/frontend-refactor-acceptance.spec.ts --reporter=list` | **通过（1 passed，47.3s，0 未捕获 JS 异常，0 后端 HTTP 5xx）** |

### E2E 实测发现并已修复的问题
1. **分页参数越界修复**：E2E 实测暴露 `WorkspaceContext` 与 `ApiTestingPage` 中 `page_size=200` 超出后端校验上限（`<= 100`），导致项目列表拉取返回 422；已统一修正为 `page_size=100` 并通过回归验证。
2. **契约枚举严格对齐**：借助 `openapi-typescript` 静态检查，修正了缺陷状态中文枚举（`待确认/处理中/已修复/已关闭/已拒绝`）、模型字段（`model_id`/`masked_api_key`）、MCP 字段（`endpoint_url`）与任务模型（`JobOut`）的 100% 一致性。

### 采集的真实页面截图（`frontend/e2e/screenshots/`）
- `01-login.png` — 平台登录页
- `02-workspace-overview.png` — 项目概览（含 ECharts 趋势与 KPI）
- `03-test-assets.png` — 测试资产（树形目录 + 列表 + 批量工具栏）
- `04-api-testing.png` — 接口测试工作台（目录 + Monaco 请求/响应面板）
- `05-scenarios-flow.png` — 业务场景编排（React Flow 可视化画布）
- `06-local-pipelines.png` — 本地流水线（原生执行器，无外部 CI）
- `07-agent-workbench.png` — Agent 工作台（SSE 对话 + 审批卡片 + 事件轨迹）
- `08-admin-users.png` — 系统管理后台（深色顶栏 + 用户管理）
- `09-admin-models-artex.png` — ARTEX 风格 AI 模型治理卡片/列表视图
- `10-admin-settings.png` — 系统配置与实时 `/healthz` 健康探针

---

## 五、向架构负责人及后端领域 Agent 反馈的契约待补齐项

当前前端已 100% 对接 `rebuild/v2` 现有 117 个真实后端 API，以下增强能力建议后续由对应后端领域 Agent 补齐契约后接入（前端当前未伪造假数据）：
1. **本地流水线（`refactor/local-execution`）**：建议新增独立 `GET/PUT /projects/{id}/pipelines/{id}/dag` 与 `GET /projects/{id}/jobs/{id}/logs`（SSE 增量日志流）接口，当前已将 YAML 配置存入 `default_params` 并通过 `JobOut` 元数据驱动只读日志展示。
2. **知识库（`refactor/knowledge-retrieval`）**：建议补充 `GET /projects/{id}/knowledge/documents/{doc_id}/chunks` 切片列表与 `POST .../reindex` 索引重建接口。
3. **AI 治理批量启停（`refactor/agent-runtime`）**：建议为 Model / Agent / Skill / MCP 补充 `PATCH .../toggle` 与 `DELETE` 接口，前端 `AiAssetCatalogView` 已预留 `batchActions` 插槽可直接挂载。
