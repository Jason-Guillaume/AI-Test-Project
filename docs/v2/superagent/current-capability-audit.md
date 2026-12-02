# 全平台既有能力端到端盘点报告（UI → 存储）

> **盘点范围**：后端 `backend/app/modules/` 15 个模块（75 张物理表、269+ `/api/v1` 端点）、`backend/app/core/`、`backend/app/workers/`、`backend/alembic/versions/`（9 个迁移）、`backend/tests/`（22 文件 / 48 用例）；前端 `frontend/src/` 18 个域（33 个页面组件、11,320 行手写源码）与 `frontend/e2e/`（3 个 Playwright 套件）。  
> **状态图例**：`verified`（前后端贯通且有测试验证）｜`backend-only`（后端真实可用但前端未接入或半接入）｜`frontend-only`（仅前端占位/未落真实服务）｜`missing`（前后端均缺失）｜`unverified`（实现存在但缺关键自动化验证或依赖外部凭据）。

---

## 1. 能力端到端状态总表

| 能力域 | 子能力 | 状态 | 后端路径 / 存储 | 前端路径 | 实测缺陷 / 缺口与复用评估 |
| --- | --- | --- | --- | --- | --- |
| **认证与权限** | 登录、登出吊销、API Token、用户/组织/项目三层 RBAC | `verified` | `system/` (`users`, `revoked_tokens`, `organizations`, `organization_members`, `api_tokens`, `audit_logs`) + `core/deps.py` | `domains/auth/`, `domains/admin-system/` | `RequireAdmin` 跳登录未带 `state.from`；工作树已有改动将项目/AI 治理写接口锁死在 `require_platform_admin`，需按新契约向授权项目维护者（`owner`）开放项目级资源 |
| **项目配置与治理** | 项目、成员、环境、Fernet 凭据、授权出站目标 | `verified` | `projects/` (`projects`, `project_members`, `environments`, `credentials`, `authorized_targets`) | `domains/projects/`, `admin-system/ProjectGovernancePage` | `AuthorizedTarget` 缺 `PATCH` 更新（删重建会级联删 `security_scan_configs`）；项目级设置目前仅挂在 `/admin/projects/*`，普通项目工作台缺「项目设置」入口 |
| **Agent 运行时（单轮）** | Pydantic AI 原生会话、流式 SSE、上下文压缩、Structured Output | `verified` | `agents/` (`agent_sessions`, `agent_messages`, `runtime.py`, `streaming.py`, `context_manager.py`) | `domains/agent-workbench/` | `streaming.py` 缺模型降级循环；单进程内存 `_CANCELLED_SESSIONS`；并发请求无会话锁会互相覆盖历史 |
| **SuperAgent 多角色编排** | Supervisor / Planner / 动态 Worker 模板 / Reviewer / 团队配置 | `missing` | 无 `agent_teams` / 计划版本 / 子 Worker 实例表 | 无首页创建、协作工作台、计划图、团队页 | **核心升级目标（P2–P3）**，复用 `AgentConfig`/`AgentSession`/`Job`/`JobEvent` |
| **任务调度与后台并发** | 统一 `Job` / `JobEvent` / 配额 / 优先级 / DAG 依赖 / 租约恢复 / RQ | `backend-only` | `execution/` (`jobs`, `job_events`, `project_execution_quotas`) + `workers/rq_worker.py` | 未接入任务中心 UI；仅流水线日志使用 SSE | 缺 `parent_job_id` / `root_job_id` / `phase` / `pause_requested`；`rq_worker` 仅注册 `pipeline` 1 个 handler；`POST /jobs/recover` **存在跨项目租户越权扫描缺陷**；`finish_job` 超时状态 `timed_out` 漏发通知 |
| **持久化 SSE 与断线续传** | 唯一事件 ID、游标续传、状态快照对账 | `backend-only`（仅 Job） / `missing`（Agent） | `GET /jobs/{id}/events/stream?after_id=` 已有；`agents/streaming.py` 全内存不落库 | `useAgentStream.ts` 无 cursor/重连恢复 | 需统一落库事件并同时支持 `Last-Event-ID` 与 `after_id` |
| **PageContext 页面感知** | 全局侧栏 `SuperAgentPanel` + 服务端二次鉴权上下文 | `missing` | `ChatTurnRequest` 与 `AgentSession` 无上下文契约 | 无全局侧栏与 `PageContextProvider` | **核心升级目标（P1/P3）** |
| **人工介入与审批流** | 延迟工具审批（`agent_approvals`）、计划确认、信息补充、统一 Inbox | `verified`（单工具审批） / `missing`（多工具、信息补充、统一 Inbox） | `agents/approval_service.py` (`agent_approvals`) | `ApprovalCardList.tsx`（仅 Agent 页右下角，未接 `/resume`） | **高危缺陷**：缺 `SELECT ... FOR UPDATE` 存在并发重放竞态；多延迟工具调用 `/resume` 失败；`/decide` 同步执行后会话卡在 `waiting_approval` 且未回填 `ToolCallPart` |
| **模型中心与路由** | 供应商管理、能力标记、连通探活、4 级路由与降级、Usage 记账 | `verified`（后端）/ `frontend-only`（部分只读） | `agents/model_center.py`, `model_probe.py` (`model_providers`, `model_configs`) | `admin-ai/ModelsManagementPage.tsx` | 前端创建模型写死 `model_kind='chat'`，不能编辑/启停/配置角色路由；无结构化输出真实探针与组织级模型策略页 |
| **Skill / Tool / MCP 治理** | 文件型 Skill 导入导出、27 平台工具、官方 MCP Python SDK | `verified`（后端）/ 部分只读（前端） | `agents/{skill_manager,tool_registry,mcp_manager}.py` | `admin-ai/{Skills,Tools,Mcp}ManagementPage.tsx` | 前端 Skill 不可编辑 `SKILL.md`/文件树；MCP 缺 `stdio` command 输入与工具开关；Tool 未接调用记录与调试；MCP 工具调用缺取消检查、审批拦截与异常捕获；`ToolSpec.timeout_seconds` 未执行 |
| **混合检索 RAG 知识库** | 8 格式解析、增量 Embedding、pgvector HNSW + TSVECTOR + trgm RRF + Rerank | `verified` | `knowledge/` (`knowledge_bases`, `knowledge_documents`, `knowledge_document_versions`, `knowledge_chunks`) | `domains/knowledge/KnowledgeBasePage.tsx` | `async_index` 用 FastAPI `BackgroundTasks` 且重复解析文件；设默认库未互斥清除旧默认；前端缺新建库、切片/版本查看、强制重建与引用到 AI 任务 |
| **需求、测试点与用例管理** | 范围树、需求导入、覆盖率、测试点、用例版本/回滚/克隆/批量/导表、生成批次草稿 | `verified`（核心）/ `backend-only`（生成批次审核流） | `test_management/`（13 个 ORM 模型、68 端点） | `domains/test-management/` | `agents/service.py` `/ai/case-generation/draft` 与工具 `generate_test_points` 为 **4 条硬编码假桩**；`plan_executor_service` 对 manual/web/script 用例写死假通过；需求/测试点缺版本与批量操作；用例缺单条 DELETE、版本 Diff 与前端真实修订对比 |
| **接口管理与调试** | 集合树、OpenAPI/cURL/Postman/Bruno 导入、在线调试、契约测试 | `verified` | `api_testing/`（3 表、17 端点） | `domains/api-testing/` | `ApiDefinition` 软删除未入回收站且占着 `(project_id, method, path)` 唯一约束导致重建报 500；`handle_debug_api` 传错覆盖字段名被静默丢弃；前端接口管理与接口测试未按职责分视图且缺表单 KV 编辑器与契约测试入口 |
| **业务场景编排** | React Flow 画布、环路检测、变量提取、断言、真实执行 | `verified` | `test_management/routers/scenarios.py` | `domains/scenarios/` | `handle_create_business_scenario` 传 `variables` 而 Schema 为 `input_params` 被静默丢弃；缺场景版本回滚与 Diff；前端缺编辑/删除场景与执行结果节点高亮回写 |
| **Web UI 自动化** | 页面对象、加密登录态、Playwright 执行、截图/Trace 证据、探索草稿 | `verified` | `web_testing/`（2 表、12 端点） | `domains/web-testing/` | `create_page_object` 唯一冲突报 500 且缺审计；`explore-draft` 绕过草稿批次写残缺 revision；前端缺截图/Trace 预览与定位诊断 |
| **自动化脚本工作区** | 多文件树、Monaco 编辑、Diff、保存/重命名/删除、版本回滚、单脚本执行 | `missing` | `automation/workspace.py` 有路径校验底座，无任何文件读写 API | `ScriptWorkspacePage.tsx` 仅 17 行占位 Alert | **必须补齐（P4）**：在 `automation/` 新增受控项目文件工作区与单脚本执行服务 |
| **安全测试** | 授权目标/非生产拦截、主动扫描审批、发现指纹去重、转缺陷草稿、可选 ZAP | `verified`（内置规则）/ `unverified`（ZAP 外部容器未启） | `security_testing/`（2 表、11 端点） | `domains/security-testing/` | 主动扫描审批无过期时间且改配置不失效；前端缺发现详情/转缺陷草稿交互与审批可视化 |
| **数据工厂** | 模板、Faker/Polyfactory 有种子生成、前置 API 造数、引用解析、清理 | `verified` | `data_factory/`（2 表、12 端点） | `domains/data-factory/` | 缺模板专用预览 API；`environment_id=None` 静默绕过生产环境检查；数据库直写隔离与清理记录待增强；前端缺新建模板入口 |
| **Mock 服务** | 规则匹配、动态响应、延迟/故障注入、场景状态机、请求日志、可选 WireMock | `verified`（内置引擎）/ `unverified`（WireMock profile 未启） | `mocking/`（2 表、10 端点） | `domains/mocking/` | 缺规则 dry-run 试跑 API；`toggle_rule` 漏审计与 WireMock 同步；场景状态纯内存；`environment_id` 运行期未过滤；日志无响应体 |
| **本地流水线与执行记录** | 本地项目/Git、DAG 校验/版本发布、RQ 异步执行、失败重跑、SSE 日志 | `verified` | `automation/`（6 表、23 端点）+ `execution/` | `domains/pipelines/`, `domains/reports/ExecutionRecordsPage` | **`agents/local_pipeline_contract.py` 存在模拟假执行（硬编码 passed 45ms）**必须替换为真实 `automation/executor.py`；`sync_repository_branches` 绕过 `GuardedTransport` SSRF 校验 |
| **缺陷与报告** | 缺陷状态机、附件评论、飞书受控匿名分享、统一报告、真 Allure、JUnit 导入 | `verified` | `defects/`（6 表、23 端点）+ `reports/`（3 表、15 端点） | `domains/defects/`, `domains/reports/` | **前端严重 Bug**：`DefectsPage` 英文筛选值与后端中文状态不匹配导致筛选失效；`DefectDetailDrawer` 非受控 Select；`ReportsPage` Allure 按钮直跳无 Bearer Token 报 401；内部缺查询 `share_item_id` 与报告分享列表 API |
| **结构化产物审核流** | 统一 `Artifact` 草稿版本、乐观锁、选择性 Diff、局部采纳、幂等业务提交 | `missing`（通用） / `backend-only`（用例批次） | 仅 `execution.artifacts`（文件元数据）与 `case_generation_drafts` | 无 `ArtifactRegistry`、无 Monaco Diff | **核心升级目标（P5）** |
| **统一回收站与站内通知** | 软删注册表、恢复冲突策略、永久删除审批、站内/飞书通知 | `backend-only`（半接入） | `recycle_bin/`（仅接入 defect/report）+ `test_management/test-recycle-bin`（割裂）+ `notifications/` | `RecycleBinPage.tsx` 未接 `/recycle-bin`；`NotificationsMenu.tsx` 未接 `batch-read` | 全仓零继承 `SoftDeleteMixin`；需将需求/测试点/用例/接口/场景/知识库文档/团队等纳入统一回收站 |

---

## 2. 跨模块关键缺陷与技术债清单（优先修复队列）

1. **P0/P2 安全与数据隔离缺陷**：
   - `execution/job_service.py:305`：`POST /projects/{project_id}/jobs/recover` 跨项目恢复并泄漏其他租户 `job_id`。
   - `automation/local_project_service.py`：`sync_repository_branches` 绕过 `GuardedTransport` SSRF 防护。
   - `agents/approval_service.py`：缺少 `SELECT ... FOR UPDATE` 行锁导致并发审批可重放；多工具延迟调用无法完整恢复；同步审批后会话卡死。
   - `reports/allure_service.py`：公开分享查看 Allure 静态资源未校验主报告 `deleted_at is None`。
   - `defects/share_feedback_service.py`：审核外部回写未校验 `pending_review` 与状态机合法性。
2. **P0/P2 虚假实现与契约失配缺陷**：
   - `agents/local_pipeline_contract.py:244`：模拟硬编码 `passed / 45ms`，未调用真实本地 Runner。
   - `agents/service.py:91` & `platform_tool_handlers.py:70`：硬编码 4 条测试点/用例桩。
   - `agents/platform_tool_handlers.py`：`handle_debug_api`、`handle_create_business_scenario` 参数名与目标 Pydantic Schema 不匹配被静默丢弃。
   - `test_management/services/plan_executor_service.py:136`：非 api/scenario 用例直接写死 `passed`。
3. **P0/P4 前端显性 Bug 与文档漂移**：
   - `DefectsPage.tsx` 状态筛选英文枚举与后端中文枚举不匹配；`DefectDetailDrawer.tsx` 使用非受控 `defaultValue`。
   - `ReportsPage.tsx` Allure 链接直跳无鉴权头返回 401。
   - `ModelsManagementPage.tsx` 写死 `chat`、`McpManagementPage.tsx` 缺 `stdio` command 输入。
   - `RecycleBinPage.tsx` 未使用统一 `/recycle-bin` 接口。
   - `frontend/AGENTS.md` 仍指向已重构删除的旧目录结构（`src/pages/`、`src/features/`、`src/shared/api/client.ts`）。
   - `backend/tests/conftest.py` 清理表时未等待 `execution_engine` 后台线程排空导致偶发 `TRUNCATE` 死锁。
