# 前端设计系统、布局规范与共享编辑器契约

## 1. 设计语言与视觉基准

以仓库现有青绿/松石绿专业主题（Light `#0F766E` / `#F5F8F7` / `#FFFFFF`；Dark `#50C6B6` / `#121B1A` / `#192523`）为唯一设计系统，结合以下 UX 参考原则：
- **Cursor 风格**：可拖拽多栏工作区、内联 Diff 选择性采纳、可控 Context 引用 Chip；
- **Linear 风格**：高密度紧凑顶栏/表格、清晰状态徽标、极简边框无嵌套卡片堆砌；
- **OpenHands 风格**：对话流与右侧执行/计划/编辑器生产区分工；
- **Bruno 风格**：接口目录树 + 请求构造 + 响应/断言/历史分离；
- **ARTEX 风格**（纯 UX 参考，零源码复用）：AI 能力中心目录卡与详情多标签页。

### 1.1 布局与排版硬尺寸

| 规范项 | 冻结目标值 | CSS Token / 实现位置 |
| --- | --- | --- |
| 全局顶栏高度 | `48px – 52px`（默认 `50px`） | `--atp-header-height: 50px` |
| 左侧主导航展开宽度 | `200px – 220px`（默认 `212px`） | `--atp-sidebar-width: 212px` |
| 左侧主导航折叠轨宽 | `56px` | `--atp-sidebar-rail: 56px` |
| 右侧共享 SuperAgent 助手面板默认宽度 | `400px`（支持拖拽缩放、收起、最大化并持久化 `localStorage`） | `--atp-assistant-width: 400px` |
| 正文字号 / 代码字号 | `13px – 14px`（正文 `13.5px` / 代码 `13px` / 小标签 `12px`） | `designTokens.ts` |
| 主题支持 | `light` / `dark` / `system`（同步 Antd 5、Monaco、ECharts、React Flow） | `ThemeProvider.tsx` |
| 分辨率与窄窗验证 | `1440×900`、`1920×1080`、`2560×1440` 及窄窗（`<=1024px`、`768px`）零横向溢出与遮挡 | Playwright E2E |

## 2. 顶栏与导航信息架构

### 2.1 紧凑顶栏组件清单
1. 品牌与空间标识（`AI-Test V2`）
2. 项目切换器（`WorkspaceSelector`，仅项目工作区展示）
3. 全局命令搜索 / 快捷跳页（支持 `⌘K` / `Ctrl+K`）
4. 运行中 AI 任务计数胶囊（点击直达 `/workspace/ai/tasks?status=running`）
5. 待处理 Inbox 徽标按钮（展示实时待处理计数，点击直达 `/workspace/ai/inbox`）
6. **SuperAgent 侧栏开关按钮**（全局唤起/收起当前页上下文协作面板）
7. 站内通知铃铛 + 主题切换（浅色/深色/跟随系统）+ 管理后台入口（仅管理员）+ 用户菜单

### 2.2 八类页面布局模板
1. **资源列表模板**：左侧目录树（可选）+ 紧凑筛选工具栏 + 表格 + 详情抽屉（测试用例、需求、缺陷、我的任务）
2. **三栏协作工作台模板**：左任务切换栏 + 中 Supervisor 持续对话区 + 右执行/计划/产物/编辑器/上下文/Trace 生产区
3. **编辑器与属性面板模板**：左文件树/节点库 + 中 Monaco/画布 + 右属性/AI 差异面板（脚本工作区、业务场景、计划 DAG）
4. **接口管理与调试模板**：左集合树 + 中请求/响应上下或双栏 + 右 SuperAgent 上下文侧栏
5. **执行与时间线模板**：运行概览 + 步骤/结果时间线 + 日志/截图/Trace 检查器（执行记录、本地流水线）
6. **能力配置目录与详情模板**：紧凑能力卡片/列表切换 + 整页多标签详情（Teams/Agents/Models/Skills/Tools/MCP）
7. **报告与分析模板**：真实统计汇总 + ECharts 趋势 + 失败聚类 + 溯源明细
8. **平台治理与审批模板**：系统管理后台与统一 Inbox/回收站

## 3. 共享组件与 `ArtifactRegistry` 契约

- **基础原语**：`SplitWorkspace`（升级支持 `autoSaveId` 持久化、折叠与最大化）、`CodeEditor` + `CodeDiffEditor`（Monaco 本地静态包支持 `python/typescript/json/yaml/markdown/shell`）、`FlowCanvasShell`（`@xyflow/react` 共享画布，支持缩放、平移、自适应布局、依赖路径高亮与节点检查）、`PageHeader`、`StateViews`（加载/空态/无权限 403/错误重试）、`StatusTag`、`CommandPalette`、`PermissionGuard`。
- **`ArtifactRegistry`（`frontend/src/shared/artifacts/ArtifactRegistry.tsx`）**：
  - 统一注册 14 种业务类型渲染器与共享编辑器：`requirement`、`test_point`、`test_case`、`api_definition`、`api_request`、`scenario_flow`、`web_step`、`script`、`data_template`、`mock_rule`、`pipeline`、`defect`、`report`、`markdown`。
  - 提供统一 `ArtifactRenderer` 与 `ArtifactDiff`（支持字段级 Diff 与 Monaco 文件级 Diff、逐项/逐块选择性采纳或拒绝）。
  - 保证从「业务页面」与「AI 协作工作台」打开同一种业务资产时加载完全相同的强类型编辑器组件。

## 4. 交互原型与缺失路由参考截图

- 可交互原型：`docs/v2/superagent/prototype/index.html`（含明确 `原型演示 · 非真实执行` 标识），覆盖全部 15 个原始设计视图与全部 20+ 缺失路由及编辑/查看/人工介入/加载/空态/无权限/报错状态。
- 独立参考截图目录：`docs/v2/superagent/screenshots/reference/`（覆盖项目概览、需求、测试点、套件与计划、Web UI 自动化、安全测试、数据工厂、Mock 服务、本地流水线、缺陷管理、项目设置、回收站、Model/Skill/Tool/MCP 详情及全部系统管理后台页面）。
