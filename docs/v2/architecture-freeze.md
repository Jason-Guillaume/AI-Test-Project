# AI-Test-Project V2 架构冻结文档（Architecture Freeze）

> 本文档为 P0 阶段冻结的 V2 目标架构契约。从 P1 起，所有模块开发必须严格遵守本架构边界、公共协议、数据库表预算与安全红线。任何涉及跨模块契约或核心协议的变更必须先更新本文档再改代码。

---

## 1. 总体架构：模块化单体（Modular Monolith）

### 1.1 后端目录结构（冻结）

```text
backend/app/
  main.py                  # FastAPI 应用工厂与统一路由挂载（仅此一处 include_router）
  core/                    # 唯一公共内核：config / database / security / errors / pagination / outbound_http / storage / crypto / audit
  modules/
    system/                # 用户、认证、组织、通知、Webhook、全局设置、API Token
    projects/              # 项目、项目成员、环境、授权出站目标
    api_testing/           # 接口集合、接口定义、OpenAPI 导入、单接口/集合调试与 Schemathesis 契约执行
    test_management/       # 测试套件、测试用例、步骤、测试计划、测试执行、测试结果、JUnit 导入
    automation/            # 统一任务调度、CI/流水线集成（Dagu/Jenkins/云效）
    defects/               # 缺陷全生命周期、活动记录、关联用例/执行、导入导出
    data_factory/          # GeniusQA 工具函数 + Faker 白名单生成器 + 数据池
    mocking/               # WireMock 外部服务管理与 Stub 元数据
    web_testing/           # Playwright 受控结构化步骤执行与产物归档
    security_testing/      # OWASP ZAP 授权范围内扫描任务与告警归集
    ai_evaluation/         # LLM / RAG / ASR / 说话人 / AI 安全统一评测编排
    agents/                # Pydantic AI 唯一 Agent Runtime、工具策略、审批、会话与消息
    knowledge/             # 知识库文档、分块、pgvector 检索
    reports/               # 执行报告、公开只读分享报告、Allure 报告元数据
  integrations/            # 外部服务客户端适配（WireMock / ZAP / Playwright MCP / LiteLLM / Langfuse / CI）
  runtime/                 # 统一异步作业执行器、SSE/WS 事件通道、文件产物存储实现
```

**强约束**：
- 每个模块默认仅包含 `models.py`、`schemas.py`、`router.py`、`service.py`，仅在复杂度真实需要时再拆分目录；
- 禁止为架构形式编写单行转发的 Manager/Facade/Handler/Adapter；
- 禁止模块间循环依赖，禁止跨模块直接操作其他模块的 ORM 表（跨模块协作只通过目标模块的 `service.py` 公开方法）。

### 1.2 前端架构（冻结）

- **技术栈**：React 18 + TypeScript `strict: true` + Vite + Ant Design 5 + `@ant-design/pro-components` + TanStack React Query + React Router + Axios（**禁止引入 Umi 工程**）。
- **页面布局规范**：统一使用 `ProLayout` 作为应用壳，`ProTable` 承载列表与筛选分页，`ModalForm`/`DrawerForm` 承载新建与编辑，所有业务页按领域模块分目录组织于 `frontend/src/pages/`。
- **契约唯一来源**：后端 OpenAPI Schema 为接口契约唯一事实源，前端 `src/types/` 与 `src/api/` 严格对齐后端 `/api/v1/*` 契约，禁止静默 mock 或假页面。

---

## 2. 平台唯一公共协议（冻结）

全平台只允许存在**一套**以下公共协议：

### 2.1 API 与错误信封协议
- 所有业务接口统一挂载在 `/api/v1/*`；仅 `/healthz` 与 `/readyz` 位于根路径。
- 统一分页请求参数：`page`（默认 1）、`page_size`（默认 20，最大 100）。
- 统一分页响应结构：`{"items": [...], "total": 0, "page": 1, "page_size": 20}`。
- 统一错误响应结构：`{"code": "ERROR_CODE", "message": "中文错误说明", "request_id": "..."}`，通过全局 `exception_handler` 与 `X-Request-ID` 中间件生成。

### 2.2 多租户与权限协议
- 权限层级：`Platform Admin` > `Organization (owner / admin / member)` > `Project (owner / tester / viewer)`。
- 所有项目级资源必须携带 `project_id`（关联所属 `organization_id`），后端鉴权依赖统一校验用户对目标组织与项目的有效角色；跨组织/跨项目未授权访问统一返回 `404`（隐藏资源存在性），角色不足返回 `403`。

### 2.3 统一任务执行与测试结果协议（核心减表基石）
- **统一任务表 `jobs`**：API 自动化、Web UI 自动化、安全扫描、CI 触发、AI 评测、知识库索引等后台异步执行统一由 `jobs` 管理生命周期（`queued` / `running` / `succeeded` / `failed` / `cancelled`），不再各自维护调度表。
- **统一测试执行与结果协议 `test_runs` + `test_results` + `artifacts`**：
  - `test_runs` 标识一次执行批次（`run_type`: `manual` / `api` / `web` / `security` / `ai_eval` / `ci_import`）；
  - `test_results` 存储每条用例/接口/评测样本的标准结果（`status`, `duration_ms`, `error_message`, `metrics_json`）；其中专业领域指标（如 ASR 的 CER/WER、说话人 DER、RAG 忠实度、ZAP 风险等级）以结构化 `metrics_json` 存储，避免为单一评测域膨胀出数十张表；
  - `artifacts` 统一登记截图、Playwright Trace、音频、Allure 归档、报告文件等对象存储元数据（大文件不入库）。

### 2.4 唯一 Agent Runtime 协议（零 LangGraph）
- 基于 **`pydantic-ai-slim`** 构建唯一 `AgentRuntime`（位于 `backend/app/modules/agents/`）；
- **上下文强制注入**：每次 Agent 运行必须注入强类型 `AgentRunDeps(db, org_id, project_id, user_id, user_role, authorized_targets)`，工具函数只能调用业务 `service.py`，禁止直接操作数据库或绕过权限；
- **高风险操作审批**：工具声明风险等级（`read` / `write` / `high_risk`）；`high_risk` 工具调用暂停生成待审批记录（`agent_approvals`），人工确认后才执行；
- **不可信数据隔离**：MCP 返回值、知识库检索片段与外部网页内容统一标记为不可信上下文；
- **会话持久化**：使用平台自有 `agent_sessions` 与 `agent_messages` 表，支持 SSE 实时流式推送工具调用与思考过程（交互形态参考 ARTEX，代码完全自研）。

---

## 3. 数据库设计冻结与表预算（40～60 张表目标）

建立全新 Alembic baseline（**不继承旧系统 114 个迁移与 210 张旧表**），新系统使用独立 PostgreSQL 数据库 `testplatform_v2`（测试库 `testplatform_v2_test`）。

### 第一阶段至全量业务表预算清单（总计 46 张表，严格落于 40～60 张规划预算内）

| 所属模块 | 规划表清单 | 表数 | 阶段 |
| --- | --- | ---: | --- |
| `system` | `users`, `organizations`, `organization_members`, `api_tokens`, `notifications`, `webhooks`, `webhook_deliveries`, `app_settings`, `audit_logs` | 9 | P1 / P2 |
| `projects` | `projects`, `project_members`, `environments`, `authorized_targets` | 4 | P1 |
| `test_management` | `test_suites`, `test_cases`, `test_steps`, `test_case_revisions`, `test_plans`, `test_plan_cases`, `test_runs`, `test_results`, `artifacts` | 9 | P2 |
| `defects` | `defects`, `defect_activities`, `defect_links` | 3 | P2 |
| `reports` | `reports`, `public_reports` | 2 | P2 |
| `api_testing` | `api_collections`, `api_definitions`, `api_assertions` | 3 | P2 / P3 |
| `data_factory` | `data_pools`, `data_pool_items` | 2 | P3 |
| `mocking` | `mock_rules` | 1 | P3 |
| `web_testing` | `web_page_objects`, `web_auth_profiles` | 2 | P3 |
| `security_testing` | `security_scan_profiles` | 1 | P3 |
| `automation` | `jobs`, `ci_integrations`, `ci_triggers` | 3 | P3 |
| `agents` | `model_configs`, `agent_configs`, `agent_sessions`, `agent_messages`, `tool_configs`, `mcp_servers`, `agent_approvals` | 7 | P4 |
| `knowledge` | `knowledge_bases`, `knowledge_documents`, `knowledge_chunks` | 3 | P4 |
| `ai_evaluation` | `eval_datasets`, `eval_samples`（执行与结果复用 `test_runs` / `test_results`） | 2 | P5 |
| **合计** | **全平台自有业务表（不含 `alembic_version`）** | **51** | P1–P5 |

> 说明：相比旧系统 **302 处 ORM 表定义 / 210 张真实库表**，V2 规划收敛至 **51 张表**（缩减约 75%），落于 40～60 张表预算中位，且覆盖全部 P1–P5 业务域；各阶段落地后均以 PostgreSQL `information_schema.tables` 实际统计验收。

---

## 4. 全局安全红线（冻结）

1. **凭据加密**：模型 API Key、CI Token、MCP 凭据、Web 认证态统一使用 `Fernet` 加密落库，响应体仅返回脱敏摘要，禁止写入日志与 LLM 上下文。
2. **SSRF 与出站防护**：所有后端发起的出站 HTTP 请求（接口调试、Schemathesis 执行、Webhook 投递、CI 回调）统一经过复用自 TestJam 的 `GuardedTransport`（一次性 DNS 解析 + 私网/元数据 IP 拦截 + IP Pinning + 禁止重定向）及项目 `authorized_targets` 校验。
3. **禁止不安全执行**：严禁 `eval`/`exec`/任意 Shell 执行；XML 解析统一使用 `defusedxml`；文件路径严格校验根目录边界防路径穿越。
4. **生产环境保护**：禁止默认管理员弱密码进入生产环境（启动校验阻断）；标记为生产环境的目标禁止数据工厂写库、破坏性测试与主动安全扫描。

---

## 5. 进入 P1 阶段的准入条件（已全部满足）

- [x] 已在独立重构分支 `rebuild/v2` 上记录旧系统基准提交 `f1cc22d3cc8191d736f6953553c258ca3fa989bc`；
- [x] 已将总控规范保存至根目录 [AGENTS.md](../../AGENTS.md) 并建立 `docs/v2/` 目录；
- [x] 已完成候选开源项目的真实源码克隆、许可证合规审查与 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) 建档；
- [x] 已完成 4 项核心 PoC（TestJam 199 项核心测试全绿、Pydantic AI 零 LangGraph 实测通过、Schemathesis 4.34.4 实测通过、GeniusQA 数据工厂工具 + Faker 实测通过）；
- [x] 已冻结 [docs/source-migration-matrix.md](../source-migration-matrix.md) 与本架构冻结文档。

**P1 实施起点**：
1. 归档旧版 `docs/` 历史文档至 `docs/legacy/`，保持旧数据库不动，在 `docker-compose.yml` 中配置 V2 独立 PostgreSQL 数据库 `testplatform_v2`；
2. 清空并重建 `backend/app/` 与 `frontend/src/` 基础工程骨架（FastAPI + SQLAlchemy 2.x + Alembic 新 baseline + React 18 + TS strict + Ant Design 5 + ProComponents）；
3. 复用 TestJam 与 FastAPI Template 源码，交付 P1 模块：`core/`、`modules/system/`（用户/认证/组织/Token）与 `modules/projects/`（项目/成员/环境/授权目标），并完成真实 PostgreSQL 迁移与全量 pytest + 前端 typecheck/build 验收。
