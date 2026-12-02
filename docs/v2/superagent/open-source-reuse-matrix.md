# 上游开源项目与产品参考合规调研矩阵（Open-Source Reuse Matrix）

## 本轮整改

本轮继续使用已安装的 Pydantic AI Slim 2.77.0、RQ 3.0.1 和 MCP SDK 2.3.0。主要复用结构化输出、流式输出、FunctionToolset、延迟工具请求、RQ 队列和现有受控 HTTP 传输。没有引入 Docker、gVisor 或新的 Agent 框架。脚本夹具只使用现有受控子进程。

> **核验时间**：2026-12-02  
> **核验方法**：逐项核实规范 GitHub 仓库地址（纠正 2 处非规范路径：`dnd-kit/dnd-kit` → `clauderic/dnd-kit`、`MockServer/MockServer` → `mock-server/mockserver`）、默认分支 `HEAD` Commit SHA、原始 `LICENSE` 文本、本地已安装依赖源码及公开文档。  
> **合规铁律**：严禁复制任何 GPL、AGPL、Commons Clause、Sustainable Use、商业限制条款或无明确许可证源码；严禁引入 `langgraph*`、`jiwer`、`funasr` 及外部 CI SDK。  
> **决策分类**：`direct dependency`（直接依赖已锁定/引入 SDK）｜`licensed source reuse`（宽松许可模式复用并更新 `THIRD_PARTY_NOTICES.md`）｜`independent implementation informed by architecture`（仅架构启发的独立实现）｜`UX reference`（仅界面与交互参考）｜`rejected`（拒绝引入）。

---

## 1. Agent 运行时与多角色委派（7 项）

| 候选仓库（规范路径） | 核验版本 / Commit SHA | 实测 LICENSE | 技术栈 & 核心依赖 | 查验源码路径与机制 | 维护 & 兼容性 | 安全影响 | 决策 | 适用范围与排除项 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `pydantic/pydantic-ai` | 已装 `pydantic-ai-slim 2.77.0` / `6b0f08ad4348` | MIT | Python / Pydantic v2 / HTTPX / OpenAI & Anthropic SDK | `pydantic_ai/agent/`, `toolsets/function.py`, `output.py`（`DeferredToolRequests` / `DeferredToolResults`）、`usage.py`（`UsageLimits` / `RunUsage`） | 极活跃（2026-12-02）；与项目 FastAPI+Pydantic2 原生契合 | 支持延迟工具强制暂停人工审批与预算上限，避免失控递归 | **direct dependency** | 平台唯一 Agent Runtime（Supervisor / Planner / Worker / Reviewer 全部构建其上）；不引入其实验性 UI |
| `openai/openai-agents-python` | `3755ba42ca0a` | MIT | Python / OpenAI SDK / Pydantic | `src/agents/handoffs.py`, `guardrails.py`, `tracing/`（Handoff 委派、输入/输出 Guardrail、Span 追踪） | 极活跃；偏绑定 OpenAI Responses API | Guardrail 拦截思路可防越权与注入 | **independent implementation informed by architecture** | 仅借鉴结构化委派、隔离上下文与 Guardrail 校验思想；不引入第二套 Runtime 避免双运行时分裂 |
| `agno-agi/agno` | `c68b242c99df` | Apache-2.0 | Python / 多模型适配 | `libs/agno/agno/team/team.py`, `workflow/`（Team 协调、角色模型路由、记忆压缩） | 活跃；依赖体系较重 | 需自行叠加多租户 RBAC 隔离 | **independent implementation informed by architecture** | 借鉴 Team 角色配置与快照理念，在本仓库用 Pydantic AI + PostgreSQL 独立实现 |
| `OpenHands/OpenHands` | `2669624901fb` | MIT | TypeScript / Python / Docker Sandbox | `openhands/controller/`, `events/stream.py`（持久化事件流、Worker 沙箱状态机、ACP 委派） | 极活跃；依赖重型容器编排 | 沙箱隔离与事件流回放安全模型优秀 | **UX reference** + **independent implementation informed by architecture** | 借鉴持久化事件流与执行生产工作区交互；不引入其容器执行层（平台锁定本地受控 Runner） |
| `anthropics/claude-code` | `cd0d917542f2` | **Commercial Terms（非开源）** | TypeScript / Node CLI | 仅审阅公开文档 `code.claude.com/docs/`（声明式权限规则、审批边界、Hook 失败关闭策略） | 商业产品 | 严禁复制或逆向任何代码 | **UX reference**（仅公开文档） | 仅参考其声明式权限审批边界与 Hook fail-closed 理念，0 代码复用 |
| `openai/codex` | `e1e967cd46c2` | Apache-2.0 | Rust / TypeScript | `codex-rs/core/src/exec_policy.rs`, `approval`（最小权限命令白名单、路径沙箱、人工确认策略） | 极活跃；Rust 栈不直接嵌入 | 路径与命令白名单策略高安全参考价值 | **independent implementation informed by architecture** | 借鉴命令/路径受控沙箱与审批策略，独立在 Python `automation/workspace.py` 实现 |
| `crewAIInc/crewAI` | `3335573b5cee` | MIT | Python | `src/crewai/crew.py`, `task.py`（角色模板与任务输出 Schema 契约） | 活跃；黑盒提示词封装过重 | 隐式自主委派难控预算与权限 | **rejected**（仅作对比） | 拒绝引入；避免第二套 Agent 运行时与不可控递归委派 |

---

## 2. 工作空间 UI 与编辑可视化组件（12 项）

| 候选仓库（规范路径） | 核验版本 / Commit SHA | 实测 LICENSE | 技术栈 & 核心依赖 | 查验源码路径与机制 | 维护 & 兼容性 | 安全影响 | 决策 | 适用范围与排除项 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `ant-design/ant-design` | 已装 `^5.21.6` / `44bb8955335b` | MIT | React 18 / TypeScript | `components/config-provider`, `theme/themes`（暗黑算法、Token 派生） | 极活跃；锁定主 UI 库 | 无额外风险 | **direct dependency** | 全站基础组件与三态主题核心 |
| `ant-design/pro-components` | 已装 `^2.8.10` / `41d1fcff9168` | MIT | React 18 / Antd 5 | `packages/table`, `packages/form` | 活跃；已锁定 | 无额外风险 | **direct dependency** | 复杂管理表格与表单按需复用 |
| `ant-design/x` | 已装 `1.5.0` / `eb72903e6d65` | MIT（`1.5.0/LICENSE`） | React 18 / Antd 5 | `node_modules/@ant-design/x`（`Bubble.List`, `Sender`, `ThoughtChain`） | 活跃；锁定 `1.5.0` 兼容 React 18 | 渲染 Markdown 需防 XSS（复用 `react-markdown`） | **direct dependency** | 协作工作台与全局 `SuperAgentPanel` 对话流 |
| `bvaughn/react-resizable-panels` | 已装 `2.1.9` / `afcd60a8f3e0` | MIT | React 18 / TypeScript | `PanelGroup`, `Panel`, `PanelResizeHandle`, `autoSaveId` 布局持久化与折叠 API | 活跃；锁定 `2.1.9` | 纯前端布局无安全风险 | **direct dependency** | 三栏协作工作台、主工作区+SuperAgent 侧栏、业务双栏统一可拖拽分栏与持久化 |
| `xyflow/xyflow` | 已装 `@xyflow/react ^13.0.3` / `9635a064f9d4` | MIT | React 18 / TypeScript | `ReactFlow`, `Background`, `Controls`, `MiniMap`, 自定义节点/边高亮 | 极活跃；已锁定 | 无额外风险 | **direct dependency** | 共享画布原语同时驱动「任务计划 DAG 图」与「业务场景编排/流水线 DAG」 |
| `microsoft/monaco-editor` | 已装 `0.58.0` + `@monaco-editor/react ^4.7.0` / `45139ddcf919` | MIT | JS/TS（本地离线静态资源） | `Editor`, `DiffEditor`（支持 `python/typescript/json/yaml/markdown/shell`） | 极活跃；Vite 本地打包无 CDN | 无外链加载风险 | **direct dependency** | 共享代码编辑器、脚本多文件编辑器、脚本/配置 `DiffEditor` |
| `apache/echarts` | 已装 `^6.1.0` / `34f4d927eafe` | Apache-2.0 | TypeScript / Canvas | `EChartBox.tsx` 按需注册图表与暗色主题 | 极活跃；已锁定 | 无 | **direct dependency** | 报告趋势、执行分析、AI Token/成本与耗时观测图表 |
| `clauderic/dnd-kit`（原清单 `dnd-kit/dnd-kit` 已纠偏） | 已装 `@dnd-kit/core ^6.3.1` / `ccaf3d583903` | MIT | React 18 / TypeScript | `SortableContext`, `useSortable`（`SortableStepsEditor.tsx`） | 稳定；已锁定 | 无 | **direct dependency** | 用例步骤、测试套件用例排序 |
| `assistant-ui/assistant-ui` | `bff8ee492648` | MIT | React / Tailwind / Radix | `packages/react/src/primitives/`（Thread / Composer / ToolFallback / BranchPicker） | 活跃；偏 Tailwind/Radix 体系，与 Antd 5 风格冲突 | 无 | **UX reference** | 参考其工具调用折叠卡、流式中断/重试与消息分支交互；不引入以防 UI 体系分裂 |
| `TanStack/table` | `6d48b56fa639` | MIT | TypeScript / React | Headless 表格列状态与虚拟化接口 | 活跃；与 Antd Table 能力重叠 | 无 | **rejected**（保留可选） | 现有 Antd 5 Table + ProTable 已满足编辑/筛选/勾选，暂不引入第二套表格栈 |
| `TanStack/virtual` | `d4a079b165be` | MIT | TypeScript / React | 虚拟滚动列表原语 | 活跃；轻量 | 无 | **rejected**（保留按需） | 当前日志已采用 CSS `content-visibility: auto`，海量日志超 1 万行时再按需引入 |
| `ueberdosis/tiptap` | `7c880161f376` | MIT | TypeScript / ProseMirror | 富文本与 Markdown 协同编辑 | 活跃；体量较大 | 富文本 HTML 需防 XSS | **rejected** | 需求与产物优先结构化表单 + Monaco Markdown 编辑，避免引入重型富文本编辑器 |

---

## 3. 测试工作流与质量工程（11 项）

| 候选仓库（规范路径） | 核验版本 / Commit SHA | 实测 LICENSE | 技术栈 & 核心依赖 | 查验源码路径与机制 | 维护 & 兼容性 | 安全影响 | 决策 | 适用范围与排除项 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `microsoft/playwright` | 已装 Py `1.64.0` & `@playwright/test ^1.64.0` / `6160f8f2f0c6` | Apache-2.0 | Python & Node/TS | 浏览器受控执行、Tracing、截图、定位器诊断与前端 E2E | 极活跃；双端已锁定 | 受控目标白名单 + 加密 `storage_state` | **direct dependency** | Web UI 自动化业务引擎 + 本轮 7 旅程与全页面真实浏览器验收 |
| `schemathesis/schemathesis` | 已装 `4.34.4` / `140ebefe543d` | MIT | Python / Hypothesis | `api_testing/contract_runner.py` OpenAPI 契约测试 | 极活跃；已锁定 | 注入 `GuardedTransport` 防 SSRF | **direct dependency** | 接口契约与边界属性测试 |
| `pytest-dev/pytest` | 已装 `9.1.1` / `f0b067d1921a` | MIT | Python | 后端回归测试与受控本地脚本执行器 | 极活跃；已锁定 | 隔离工作目录与白名单参数执行 | **direct dependency** | 全量自动化回归 + 脚本工作区受控测试运行 |
| `allure-framework/allure2` | `allure-pytest 2.13.5` / `f61495a41b49` | Apache-2.0 | Java CLI + Python 插件 | `reports/allure_service.py` 校验真实目录结构与静态托管 | 活跃；CLI 独立调用 | Zip Slip 校验 + 鉴权访问 | **direct dependency**（CLI/插件） | 真实 Allure 报告归档与展示（未装 CLI 诚实报错） |
| `wiremock/wiremock` | Docker `3.10.0-alpine` / `ff26b2556437` | Apache-2.0 | Java（独立容器） | `mocking/wiremock_adapter.py` 可选 Stub 同步 | 活跃；独立 Profile | 仅内网 Admin API 通信 | **direct dependency**（可选服务） | 可选外部 Mock 引擎（内置 PG 引擎为默认主力） |
| `usebruno/bruno` | `4d1d8549542b` | MIT | JS/Electron | `packages/bruno-lang`（集合/请求/环境/断言/前置后置脚本布局） | 极活跃；Electron 架构不同 | 无 | **UX reference** | 接口管理与接口调试界面参考 + 保留已有 `.bru` 导入解析 |
| `hoppscotch/hoppscotch` | `f690151d3f26` | MIT | Vue / TS | 请求/响应拆分栏与断言可视化 | 极活跃；Vue 栈不兼容 | 无 | **UX reference** | 仅参考接口调试三态响应检验 UX |
| `Kong/insomnia` | `0560378d5148` | Apache-2.0 | Electron / React | 环境切换与集合版本组织 | 活跃；桌面栈不同 | 无 | **UX reference** | 仅参考环境变量与接口分组交互 |
| `mock-server/mockserver`（原清单 `MockServer/MockServer` 已纠偏） | `64a77d338a2c` | Apache-2.0 | Java | HTTP Expectation 匹配模型 | 维护较缓；与 WireMock 重复 | 无 | **rejected** | 已有内置 Mock 引擎 + 可选 WireMock，不引入重复服务 |
| `apache/jmeter`（官方镜像，原 `jmeter/jmeter` 已纠偏） | `0cb0f3b0a39e` | Apache-2.0 | Java | 线程组与采样器模型 | 活跃；重量级 JVM 压测栈 | 无 | **rejected** | 本轮聚焦功能/API/场景/UI/安全/AI 协作，不引入 JVM 压测引擎 |
| `metersphere/metersphere` | `3f415a70ceb8` | **GPLv3（带附加版权条款）** | Java / Vue | 仅公开能力对照 | 活跃；**许可证与栈均冲突** | **严禁复制任何源码** | **rejected**（仅作合规排除记录） | 零源码复用 |

---

## 4. 能力中心、知识库与协议生态（9 项 + 4 个公开产品参考）

| 候选仓库 / 产品 | 核验版本 / Commit SHA | 实测 LICENSE | 技术栈 & 核心依赖 | 查验源码路径与机制 | 维护 & 兼容性 | 安全影响 | 决策 | 适用范围与排除项 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `modelcontextprotocol/python-sdk` | 已装 `mcp 2.3.0` / `77001c96f950` | MIT | Python / AnyIO / HTTPX | `agents/mcp_manager.py`（`ClientSession`, `stdio_client`, `streamable_http_client`, Tool/Resource/Prompt 发现） | 极活跃；已锁定 | 强制禁任意命令执行、限制出站 SSRF、返回标 `UNTRUSTED_MCP_DATA` | **direct dependency** | 平台唯一官方 MCP 客户端接入层 |
| `modelcontextprotocol/inspector` | `2069a1a4d8c7` | MIT → Apache-2.0 过渡 | TypeScript / React | Tools/Resources/Prompts 发现、Schema 表单与调用日志调试 UX | 极活跃 | 仅参考前端调试交互 | **UX reference** | 指导 `/admin/mcp` 详情页的工具/资源/提示发现与受控调试面板 |
| `langfuse/langfuse` | 已装 SDK `5.0.2` / `896d83e7f7b0` | MIT（核心）+ EE 商业条款（`ee/` 目录） | Python SDK / TS | `core/observability.py`（未配置 Key 自动 no-op）+ Trace/Span/Usage/Cost 模型 | 极活跃；已锁定 SDK | 仅调用 MIT SDK 上报脱敏指标，绝不触碰 `ee/` | **direct dependency**（SDK） | 可选外部链路追踪上报；同时在本地 DB 保留脱敏全链路观测 |
| `infiniflow/ragflow` | `ca7e712f7222` | Apache-2.0 | Python / Infinity / ES | 文档结构感知切片、混合召回与引用高亮溯源设计 | 极活跃；依赖重型检索引擎 | 外部文档视不可信数据 | **independent implementation informed by architecture** | 借鉴切片元数据与引用溯源展示，依托已有 PostgreSQL pgvector + TSVECTOR + trgm 引擎实现 |
| `run-llama/llama_index` | `6c0bca0a5ec8` | MIT | Python | 检索器与节点后处理抽象 | 极活跃；引入会与现有轻量 RAG 栈重叠 | 依赖树大 | **rejected** | 已有实测通过的 pgvector 混合检索，避免重型框架膨胀 |
| `RuoJi6/ARTEX` | `3715e4360c52` | **AGPL-3.0** | Python / Vue | 仅公开能力目录与详情 Tab 信息架构 | **AGPL 严禁复制源码** | 许可证强传染 | **UX reference**（零源码） | 仅参考 AI 能力中心目录卡片与详情 Tab 组织，零代码复制 |
| `open-webui/open-webui` | `926f826eaef6` | **Open WebUI License（受限）** | Python / Svelte | 仅公开多模型切换与会话布局 | 受限许可，**禁复制源码** | 许可证受限 | **UX reference**（零源码） | 仅参考模型选择与对话面板交互 |
| `langgenius/dify` | `1c1796dbe9c5` | **Modified Apache-2.0（含商业附加条款）** | Python / Next.js | 仅公开工作流节点编排与知识库召回测试思路 | 受限附加条款，**禁复制源码** | 许可证受限 | **UX reference**（零源码） | 仅参考知识库召回调试卡片交互 |
| `n8n-io/n8n` | `1912f3377fdb` | **Sustainable Use License（非 OSI 开源）** | TypeScript | 仅公开节点输入输出检查交互 | 非自由开源，**禁复制源码** | 许可证受限 | **UX reference**（零源码） | 仅参考 DAG 节点检查器交互 |
| **Cursor** (`cursor.com`) | 公开产品文档 | 商业产品 | — | 可调多栏工作区、内联 Diff 局部采纳、Context Chip 管理、Hook `failClosed` | 商业参考 | 仅 UX 参考 | **UX reference** | 指导协作工作台、脚本 Diff 局部采纳与页面上下文引用交互 |
| **Linear** (`linear.app`) | 公开产品文档 | 商业产品 | — | 紧凑高密度工具栏/列表、快捷命令面板、键盘焦点与清晰状态徽标 | 商业参考 | 仅 UX 参考 | **UX reference** | 指导 48-52px 顶栏、高信息密度测试资产表格与待办 Inbox |
| **Claude Code** (`code.claude.com/docs/`) | 公开产品文档 | 商业产品 | — | 工具权限边界、人工审批确认卡、独立只读审查模式 | 商业参考 | 仅 UX 参考 | **UX reference** | 指导高风险操作审批卡（展示请求者/对象/环境/参数/影响面） |
| **OpenHands** (`docs.openhands.dev`) | 公开产品文档 | MIT 文档/产品 | — | 对话区与右栏执行/编辑生产区分工、任务事件时间线 | 活跃 | 仅 UX 参考 | **UX reference** | 指导三栏协作工作台右栏 Tab（执行/计划/产物/上下文/Trace） |

> **合规声明**：本轮实施沿用仓库已锁定的宽松许可依赖（`pydantic-ai-slim`, `mcp`, `langfuse`, `antd`, `@ant-design/x`, `react-resizable-panels`, `@xyflow/react`, `monaco-editor`, `echarts`, `@dnd-kit/*`, `playwright`, `schemathesis`, `pytest`, `rq`），未复制任何受限许可源码；后续若新增任何第三方依赖，须同步更新 `THIRD_PARTY_NOTICES.md` 与 `docs/source-migration-matrix.md`。
