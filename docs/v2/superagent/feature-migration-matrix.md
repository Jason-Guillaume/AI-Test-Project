# 全量功能迁移与升级矩阵（Feature Migration Matrix）

## 本轮整改

现有业务入口继续使用，工作台增加独立对话流、控制确认、任务级模型选择以及同源的用例步骤编辑。

> **核心原则**：AI 工作台以「任务」为中心，测试工作区以「资产」为中心，二者互不替代；手工编辑、委派 AI 执行与人工修改回传均复用同一套业务对象、Service 与权限校验，绝不因简化导航而静默删除、复制或降级任何既有能力。

| 业务域 | 既有能力 | 目标落点（导航分组 / 页面） | 归属角色 | 复用核心后端 Service / 表 | 保留操作 | 本轮补齐 / 升级项 | 验收用例 / 旅程 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **AI 工作台** | 单轮 Agent 对话与审批 | AI 工作台 → 新建任务 / 协作工作台 / 我的任务 / 待处理事项 | Agent Runtime + Frontend | `AgentSession`, `AgentMessage`, `AgentApproval`, `Job`, `JobEvent` | 流式对话、挂载 Skill、选模型、停止/恢复、工具审批 | 首页三模式入口（直聊/执行/先规划）、三栏可缩放协作工作台、Supervisor 持续对话、React Flow 版本计划图、并发 Worker 控制、持久化 SSE 游标续传、统一 Inbox | 旅程 1, 2, 3, 4, 7 |
| **全局 AI 协作** | 无（仅独立页） | 全项目工作区右侧常驻可收起 `SuperAgentPanel` | Shared UI + Agent Runtime | 共享 `PageContextProvider` + 任务与会话 API | 无破坏性改动 | 页面上下文提示 + 服务端二次鉴权/版本核验/脱敏、资源引用增删、会话切换、不离页委派 | 旅程 2 |
| **项目概览** | 指标卡与快捷入口 | 项目概览 | Workspace | `projects/`, `execution/`, `reports/`, `agents/` | 资产统计、快捷跳转 | 增加活跃 AI 任务、待处理 Inbox 计数、最近测试与流水线执行联动 | E2E-OVERVIEW |
| **需求与测试点** | 需求/范围/策略/测试点/覆盖率 | 测试资产 → 需求与测试点 | Test Management | `TestRequirement`, `TestScope`, `TestStrategy`, `TestPoint`, `CaseGenerationBatch` | 目录浏览、导入、CRUD、覆盖率矩阵 | 补齐需求版本快照/对比、批量编辑/删除、测试点批量操作、AI 缺口分析草稿联动 | E2E-REQ-TP |
| **测试用例** | 套件树、表格、详情抽屉、版本回滚、导入导出 | 测试资产 → 测试用例 | Test Management + Artifact | `TestCase`, `TestCaseRevision`, `CaseGenerationBatch`, `CaseGenerationDraft` | 新建/编辑/复制/批量编辑删除、标签优先级步骤、导入导出、版本回滚、评审归档 | 接入共享用例编辑器与 `ArtifactDiff` 真实修订对比、乐观锁 `version` 校验、单条删除、不离页选定用例委派 AI 补齐/去重/纠偏 | 旅程 1, 2 |
| **套件与计划** | 套件树、重排、计划编排、执行与失败重跑 | 测试资产 → 套件与计划 | Test Management + Execution | `TestSuite`, `TestPlan`, `TestPlanItem`, `TestRun` | 关联用例、环境/参数/调度、进度与结果、失败重跑 | 修复非 API 用例假通过语义（诚实标记待手工/绑定自动化）、增加基于实测证据的范围与风险 AI 建议 | E2E-PLANS |
| **接口管理与接口测试** | 单页混合目录与调试 | 测试资产 → 接口管理；自动化测试 → 接口测试（共享同一资产与编辑器） | API Testing | `ApiCollection`, `ApiDefinition`, `ApiDebugHistory`, `HttpExecutionKernel` | OpenAPI/cURL/Postman 导入、请求头/参数/体/认证/变量/钩子/断言、响应历史、契约测试 | 拆分定义管理视图与调试批量执行视图并共享编辑器；修复软删除唯一键冲突与回收站接入；新增表单化 KV/批量参数化执行与 AI 契约/边界/权限/幂等建议 | 旅程 1, E2E-API |
| **业务场景** | React Flow 场景画布与执行 | 测试资产 → 业务场景 | Test Management + Shared Canvas | `BusinessScenario`, `BusinessScenarioRevision` | 节点编排、变量提取、断言、环路校验、真实执行 | 与任务 DAG 共享 React Flow 画布原语；补齐编辑/删除/单节点调试/版本回滚与 Diff、执行结果回写节点状态、AI 异常分支草稿原地编辑 | E2E-SCENARIO |
| **Web UI 自动化** | 页面对象、加密登录态、Playwright 执行与探索 | 自动化测试 → Web UI 自动化 | Web Testing | `WebPageObject`, `WebAuthProfile`, `execution_service`, `explore_service` | 页面对象/定位器/步骤/等待/断言、截图与 Trace | 接入截图与 Trace 实景诊断面板、修复探索草稿版本完整性、支持步骤关联脚本与 AI 定位修复建议 | E2E-WEB |
| **自动化脚本** | 占位 Alert 页（后端 0 文件 API） | 自动化测试 → 自动化脚本 | Automation + Artifact | `LocalProject`, `workspace.py` + 新增受控文件与版本服务 | 保留本地项目绑定与白名单路径校验 | **全量补齐**：多文件树、多标签 Monaco 编辑、搜索、新建/重命名/删除、保存/版本/Diff/局部重新生成/回滚、受控单脚本执行与日志报告回溯 | 旅程 5 |
| **安全测试** | 授权扫描配置、主动审批、发现去重、转缺陷 | 自动化测试 → 安全测试 | Security Testing | `SecurityScanConfig`, `SecurityFinding` | 授权目标/非生产拦截、主动扫描审批、发现证据与转缺陷草稿 | 强化审批过期与配置变更自动失效、AI 风险解释与修复建议、严格禁未授权目标/生产变更/自动建缺陷 | E2E-SECURITY |
| **数据工厂** | 模板、Faker/Polyfactory、数据池、API 造数与清理 | 测试工具与资源 → 数据工厂 | Data Factory | `DataTemplate`, `DataPool`, `generators.py` | 模板规则、批量生成、导入导出、引用解析、清理历史 | 补齐模板直接预览、强制环境校验与独立数据库写隔离授权/预览/审计、前端新建模板与清理追溯 | E2E-DATA |
| **Mock 服务** | 规则匹配、动态响应、延迟/故障、场景、日志 | 测试工具与资源 → Mock 服务 | Mocking | `MockRule`, `MockRequestLog`, `wiremock_adapter.py` | 规则 CRUD、动态响应、延迟、请求历史、启停 | 补齐规则 dry-run 试跑、修复 `toggle_rule` 审计与 WireMock 同步、持久化场景状态与响应体日志、可编辑 AI Mock 规则建议 | E2E-MOCK |
| **知识库** | 库/文档 CRUD、8 格式解析、混合检索与 Rerank | 测试工具与资源 → 知识库 | Knowledge (RAG) | `KnowledgeBase`, `KnowledgeDocument`, `KnowledgeDocumentVersion`, `KnowledgeChunk` | 上传解析、切片、重建、版本、批量删恢复、混合检索与 Rerank | 索引任务接入统一 `Job` 队列、前端补齐库管理/切片查看/引用到 AI 任务、端到端验证授权切片到模型上下文与可见引用（禁跨项目越权召回） | 旅程 6 |
| **本地流水线与执行记录** | 本地项目、DAG 流水线、RQ 执行、SSE 日志、测试运行记录 | 执行中心 → 本地流水线 / 执行记录 | Automation + Execution | `Pipeline`, `PipelineVersion`, `PipelineRun`, `Job`, `TestRun`, `TestResult` | 本地受控步骤、环境凭据、暂停/取消/重跑、日志与产物 | 彻底移除 `local_pipeline_contract.py` 假执行改为真实本地 Runner、修复 `sync_repository_branches` SSRF 校验、执行记录与我的任务统一解析 `Job`/`JobEvent` | E2E-PIPELINE |
| **缺陷与报告** | 缺陷流转、附件评论、飞书分享、统一报告、Allure、JUnit | 质量管理 → 缺陷管理 / 测试报告 | Defects + Reports | `Defect`, `DefectShareBatch`, `Report`, `PublicReport`, `AllureReportVersion` | 状态机、批量操作、外部分享、报告趋势与真实 Allure | 修复前端英文状态筛选与 Allure 401 Bug；补齐内部查询分享项与报告分享列表 API；基于真实运行聚类生成缺陷草稿与摘要 | E2E-DEFECT-REPORT |
| **项目设置与回收站** | 仅管理员后台可见项目配置；两套割裂回收站 | 项目设置（项目维护者可用）；回收站（统一注册表） | Projects + Recycle Bin | `Project`, `Environment`, `Credential`, `AuthorizedTarget`, `RecycleBinRecord`, `RecyclePurgeApproval` | 成员/环境/凭据/授权目标治理；软删/恢复/审批清理 | 项目工作台开放受权项目维护者「项目设置」与项目级 AI 资源配置；合并 `test_management`/`api_testing`/`knowledge`/`agents` 软删资产接入统一回收站与冲突恢复 | E2E-SETTINGS-RECYCLE |
| **系统管理与 AI 能力中心** | 管理员概览、用户/组织/项目治理、5 类 AI 资源半只读 | 独立管理后台 → 概览/用户组织/项目治理/权限凭据/AI 能力中心（6 类：Teams/Agents/Models/Skills/Tools/MCP）/审计/系统配置 | System + Agents Admin | `ModelProvider`, `ModelConfig`, `AgentTeam`, `AgentConfig`, `AgentSkill`, `McpServer`, `ToolExecutionLog` | 独立后台隔离、全局审计与系统配置 | **新增 Teams（第 6 类）与 6 类资源完整生命周期**（增改/复制/启停/版本发布回滚/探活/调试/日志/受控删除）、项目级资源对项目 `owner` 放行、全链路 Trace 关联与密钥脱敏 | E2E-ADMIN-AI |
