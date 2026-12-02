# SuperAgent 协作工作空间产品与系统架构契约

## 1. 核心定位与不可违反边界

AI-Test-Project V2 保持**模块化单体（Modular Monolith）**形态：
- **唯一后端底座**：FastAPI + SQLAlchemy 2.x + Pydantic 2.x + PostgreSQL 16 (pgvector) + Alembic + Redis/RQ + APScheduler + 本地受控 Runner + 唯一 Agent 运行时 `pydantic-ai-slim`。
- **唯一前端底座**：React 18 + strict TypeScript + Vite + Ant Design 5 + ProComponents + Ant Design X + `react-resizable-panels` + `@xyflow/react` + Monaco Editor + ECharts + TanStack React Query + React Router + Axios。
- **双中心共生**：
  - **AI 工作台（任务中心）**：以任务、对话、计划 DAG、并发 Worker、人工介入 Inbox 和产物审核为中心；
  - **测试工作区（资产中心）**：以需求/测试点、用例、套件计划、接口、场景、UI、脚本、安全、数据工厂、Mock、知识库、流水线、执行记录、缺陷、报告为中心；
  - **共享业务对象与服务**：人工手工编辑、委派 AI 生成/修改与审核回传均操作同一套业务表、Service 与 RBAC，绝不维护两套并行资产库。

## 2. 模块依赖拓扑（严格零环）

```text
core (auth/deps/contracts/crypto/redaction/storage/outbound_http/soft_delete)
  ↑
system (users, orgs, api_tokens, audit_logs)
  ↑
projects (projects, members, environments, credentials, authorized_targets)
  ↑
execution / reports / notifications / recycle_bin (Job, JobEvent, TestRun, TestResult, Artifact, Report, Notification, RecycleBin)
  ↑
业务域模块 (api_testing, test_management, defects, data_factory, mocking, web_testing, security_testing, automation, knowledge)
  ↑
agents (SuperAgent 编排层：Team, Task, Plan, WorkerRun, HumanRequest, DraftArtifact, Events, Model/Skill/Tool/MCP)
```

> 所有新增跨模块调用均严格满足 `backend/pyproject.toml` 中的 `import-linter` 契约，业务模块绝不反向导入 `app.modules.agents`。

## 3. 空间治理与权限分离

1. **项目工作空间（`/workspace/*`）**：面向日常测试与协作；授权项目维护者（`project_owner`）可在「项目设置」中维护本项目成员、环境、凭据、授权目标及项目级 AI 资源（Teams、Agents、Skills、MCP），无需平台管理员身份。
2. **独立系统管理后台（`/admin/*`）**：面向平台管理员（`is_admin=True`），负责用户/组织管理、跨组织项目治理、组织级模型中心（供应商/密钥/成本策略）、受控内置工具只读治理、全局审计与系统配置。
3. **统一底座复用**：
   - 会话：`AgentSession` + `AgentMessage`
   - 作业与事件：`Job` + `JobEvent` + `SuperAgentEvent`
   - 测试结果：`TestRun` + `TestResult` + `Artifact`
   - 能力与审批：`AgentTeam` + `AgentConfig` + `ModelConfig` + `AgentSkill` + `McpServer` + `AgentApproval` + `ToolExecutionLog`

## 4. 端到端协作闭环

1. **任务发起**：在「新建任务」或任意业务页右侧 `SuperAgentPanel` 发起问题/任务，附带前端 `PageContext` 提示。
2. **服务端鉴权与路由**：Supervisor 校验项目权限、解析并复核上下文资产版本与脱敏片段；简单问答直接流式回复，复杂任务交由 Planner 生成结构化 DAG 计划并校验合法性。
3. **并发执行与持续对话**：父任务 `Job` 协调就绪子 Worker `Job`（默认最大并发 3），等待时不占 Worker 槽位；Supervisor 对话框全程可响应。
4. **人工介入与产物审核**：缺信息/高风险动作仅阻塞受影响分支；Worker 输出为结构化草稿经 Reviewer 复审后进入共享编辑器与 Diff 视图；人工编辑保存新修订，乐观锁阻止陈旧 AI 覆盖人工改动。
5. **幂等入库与全链路溯源**：批准选定版本后经对应业务 Service 幂等落库，回写关联 `task_id` / `artifact_revision` / `job_id` / `trace_id`。
