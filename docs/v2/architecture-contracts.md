# AI-Test-Project V2 并行开发公共架构契约

> **生效基线**：分支 `refactor/platform-foundation`（基于 `rebuild/v2` `229d859`）  
> **适用对象**：公共底座、执行底座、测试业务模块、RAG 知识库、Agent 工作台、前端统一工程等全部并行开发 Agent。  
> **核心代码映射**：`backend/app/core/contracts.py`、`backend/app/core/deps.py`、`backend/app/core/soft_delete.py`、`backend/app/core/storage.py`、`backend/app/core/redaction.py`。

---

## 1. 不可违反的全局约束

1. **主体技术栈锁定**：后端 Python + FastAPI + SQLAlchemy 2.x + Pydantic 2.x + PostgreSQL + Alembic + Redis + pytest；前端 React 18 + TypeScript strict + Vite + Ant Design 5 + ProComponents + TanStack React Query + React Router + Axios。
2. **禁止 LangGraph**：严禁直接或间接引入 `langgraph*`，唯一 Agent 框架为 `pydantic-ai-slim`。
3. **禁止 AI/语音评测能力**：不开发 AI 评测、ASR 评测、FunASR 调优、说话人评测（`ai_evaluation`、`jiwer` 等能力已清理）。
4. **纯本地流水线执行**：流水线仅允许平台内部本地 Runner 执行，禁止接入 Jenkins、Dagu、云效或其他外部 CI 平台。
5. **禁止 Mock/空实现冒充真实功能**：所有接口必须具备真实持久化、权限校验与真实状态流转。
6. **分支与数据库隔离**：不得覆盖 `main` 分支，不得连接或修改旧生产数据库。

---

## 2. 业务模块所有权与并行开发边界清单

每个领域 Agent **只允许修改自身负责的目录**。全局路由注册（`backend/app/main.py`）、依赖清单（`backend/requirements.txt`、`frontend/package.json`）、数据库迁移链（`backend/alembic/versions/`）、公共配置（`backend/app/core/`、`compose.yaml`）、质量门禁（`scripts/quality_gate.py`、`pyproject.toml`）均由**基础架构与质量负责人**最终审核合并。

| 领域团队 / Agent | 独占后端目录 | 独占前端目录 | 禁止越界修改 |
| --- | --- | --- | --- |
| **公共底座（Platform Foundation）** | `backend/app/core/`、`backend/app/modules/system/`、`backend/app/modules/projects/`、`backend/app/main.py`、`backend/alembic/`、`scripts/` | `frontend/src/api/client.ts`、`frontend/src/auth/`、`frontend/src/layouts/`、`frontend/src/components/`、`frontend/src/pages/{Login,Dashboard,Organizations,Projects,AuditLogs,AdminUsers}/` | —（总控与集成审核） |
| **执行底座（Execution & Local Runner）** | `backend/app/modules/execution/`、`backend/app/modules/automation/`、`backend/app/modules/reports/` | `frontend/src/api/testing.ts`（执行与报告部分）、`frontend/src/pages/{Automation,Reports}/` | `core/`、`system/`、`projects/`、`main.py`、`alembic/` |
| **测试业务（Test & API & Defects）** | `backend/app/modules/api_testing/`、`backend/app/modules/test_management/`、`backend/app/modules/defects/`、`backend/app/modules/data_factory/`、`backend/app/modules/mocking/`、`backend/app/modules/web_testing/`、`backend/app/modules/security_testing/` | `frontend/src/pages/{ApiTesting,TestManagement,Defects,Toolbox}/` | `core/`、`system/`、`projects/`、`main.py`、`alembic/` |
| **知识库（RAG Knowledge）** | `backend/app/modules/knowledge/` | `frontend/src/pages/AiCenter/`（知识库标签页） | `core/`、`system/`、`projects/`、`agents/`、`alembic/` |
| **Agent 工作台（Agent Runtime）** | `backend/app/modules/agents/`、`skills/` | `frontend/src/api/aiWorkspace.ts`、`frontend/src/pages/{AgentWorkbench,AiCenter}/` | `core/`、`system/`、`projects/`、`main.py`、`alembic/` |

### 2.1 跨模块依赖方向（Import Linter 强制检查）

```text
core (底层公共内核：无任何模块依赖)
  ↑
system (用户/认证/组织/Token/审计：仅依赖 core，禁止反向依赖 projects 或任何业务模块)
  ↑
projects (项目/成员/环境/凭据/授权目标/工作台概览：仅依赖 core, system)
  ↑
execution / reports (统一执行与报告协议：仅依赖 core, system, projects)
  ↑
业务模块 (api_testing, test_management, defects, data_factory, mocking, web_testing, security_testing, automation, knowledge)
  ↑
agents (最上层编排：通过明确服务接口调用业务模块与 knowledge，禁止其他模块反向依赖 agents)
```

### 2.2 数据库变更协同规范

1. 领域 Agent 仅在所属模块的 `models.py` 中声明 ORM 模型变更，并附带 `CHANGELOG` / 变更说明（表名、字段、索引、外键、回滚语义）。
2. **禁止**领域 Agent 私自修改已发布的 Alembic `revision` / `down_revision` 或私自插入冲突迁移脚本。
3. 由公共底座负责人统一审核模型、生成具名迁移文件（例如 `add_project_member_indexes.py`）并执行 `upgrade head` → `downgrade -1` → `upgrade head` 与空库初始化验证。

---

## 3. 统一用户与项目权限上下文契约

代码位置：`backend/app/core/deps.py`、`backend/app/core/contracts.py`。

```python
@dataclass(frozen=True)
class AuthContext:
    user_id: int
    username: str
    is_admin: bool
    token_jti: str | None = None
    token_expires_at: datetime | None = None
    auth_type: Literal["jwt", "api_token"] = "jwt"

@dataclass(frozen=True)
class ProjectContext:
    auth: AuthContext
    organization_id: int
    project_id: int
    effective_role: Literal["owner", "tester", "viewer"]
```

### 管理后台与普通项目工作台权限边界

| 区域 | 依赖入口 | 允许角色 | 越权响应约定 |
| --- | --- | --- | --- |
| **平台管理后台**（`/users`、全局配置、跨组织治理） | `Depends(require_platform_admin)` | 仅 `auth.is_admin == True` | 非管理员统一返回 `403 FORBIDDEN` |
| **组织工作台**（`/organizations/{organization_id}/*`） | `require_org_role(db, auth, org_id, min_role=...)` | `owner > admin > member` | 非组织成员返回 `404`（隐藏存在性）；角色不足返回 `403` |
| **项目工作台**（`/projects/{project_id}/*`） | `resolve_project_context(db, auth, project_id, min_role=...)` | `owner > tester > viewer`（平台管理员与组织 `owner/admin` 自动视为项目 `owner`） | 非组织/非项目成员返回 `404`；角色不足返回 `403` |

---

## 4. Job / TestRun / TestResult / Artifact / Report 接口契约

全平台只允许存在**一套**执行与报告数据协议，定义在 `backend/app/core/contracts.py` 与 `backend/app/modules/execution/`、`backend/app/modules/reports/`：

1. **JobState**：`queued` → `running` → `succeeded | failed | cancelled | timeout`。必须携带 `organization_id`、`project_id`、`job_type`、`idempotency_key`、`timeout_seconds`、`progress (0..100)`。
2. **TestRunContract**：关联唯一 `job_id`，记录 `run_type`（`manual | api | scenario | web | local_pipeline | security | ci_import`）、统计计数（`total/passed/failed/skipped`）、`duration_ms`、`summary_json`。
3. **TestResultContract**：归属 `run_id` + `project_id`，状态枚举 `passed | failed | blocked | skipped | error`，包含 `step_logs`、`metrics_json`、`error_message`。
4. **ArtifactContract**：大文件（截图、Playwright Trace、日志、报告正文）严禁入 PostgreSQL；必须通过 `app.core.storage.save_artifact_bytes()` 写入受控根目录（`Path.is_relative_to` 强校验防路径穿越），数据库仅存相对路径、字节大小与 SHA-256。
5. **ReportContract**：关联 `run_id`，汇总指标与产物链接；公开分享必须具备独立随机 token、过期时间与可吊销状态。

---

## 5. 本地 Runner 调用及任务取消契约

平台流水线与自动化执行**仅允许本地受控 Runner 执行**，严禁外部 CI 平台依赖：

- `LocalRunnerRequest`：`job_id`、`project_id`、`workspace_dir`（受控隔离目录）、`command_kind`（白名单动作类型，严禁任意未受控 shell 拼接）、`env_vars`（自动脱敏且不含平台密钥）、`timeout_seconds`。
- `LocalRunnerResult`：`status`、`exit_code`、`duration_ms`、`stdout_artifact_path`、`stderr_artifact_path`、`parsed_results: list[TestResultContract]`。
- `TaskCancellationToken`：支持 `cancel(reason)` 与 `is_cancelled()` 检查；Runner 在步骤边界与子进程心跳处轮询取消信号，取消后必须在限定宽限期内终止子进程并将 Job/TestRun 置为 `cancelled`。

---

## 6. 业务场景执行契约

- `ScenarioStepSpec`：`step_order`、`name`、`step_type`（`api | web | data_setup | assertion | wait`）、`target_ref_id`、`extractors`（JSONPath/正则变量提取）、`assertions`、`continue_on_failure`。
- `ScenarioExecutionContext`：维护当前执行的 `project_id`、`environment_id`、`variables`（运行态变量上下文）、`cancellation_token` 与单步日志列表。
- 执行结果统一写入 `TestRun(run_type="scenario")` 与 `TestResult`，不得自建独立结果表。

---

## 7. Agent Tool 注册及调用契约

唯一 Agent 框架为 **Pydantic AI**（严禁 LangGraph）：

- `ToolRiskLevel`：`read_only`（只读查询）、`write_low`（低风险草稿生成）、`side_effect_high`（执行器触发、批量写入、删除等高风险动作）。
- `AgentToolDefinition`：`name`、`description`、`risk_level`、`required_project_role`（默认 `viewer`，写操作至少 `tester`）、`requires_human_approval: bool`、`input_schema`、`handler`。
- **安全强制约束**：
  1. 工具调用必须接收 `ProjectContext`，不得绕过 RBAC 直接读写跨项目数据；
  2. `side_effect_high` 或 `requires_human_approval=True` 工具必须暂停生成审批单，等待人工确认后方可执行；
  3. 外部网页、MCP、知识库返回文本一律视为不可信数据，严禁直接拼接为系统指令或执行命令。

---

## 8. RAG 检索接口及引用结果契约

- `RagQueryRequest`：`project_id`、`query`、`top_k (1..20)`、`min_score (0.0..1.0)`、`document_ids: list[int] | None`。
- `RagCitation`：`document_id`、`document_title`、`chunk_id`、`chunk_index`、`score`、`snippet`、`source_uri`、`untrusted_data: Literal[True] = True`。
- `RagSearchResponse`：`query`、`citations: list[RagCitation]`、`retrieval_mode`（`hybrid | vector | keyword`）、`latency_ms`。
- 检索结果必须严格按 `project_id` 隔离，禁止跨项目召回。

---

## 9. 软删除、回收站与通知契约

### 9.1 软删除与资源恢复（`backend/app/core/soft_delete.py`）

- 支持软删除的核心实体统一继承 `SoftDeleteMixin`（提供 `deleted_at: Mapped[datetime | None]` 字段与 `is_deleted` 属性）。
- 列表与详情查询默认通过 `active_only(stmt, Model)` 过滤已删除记录。
- 删除操作调用 `soft_delete_entity(entity)` 写入 `deleted_at = utcnow()` 并记录审计日志；回收站恢复调用 `restore_entity(entity)` 清空 `deleted_at` 并记录审计日志；彻底清理（purge）仅允许项目 `owner` 或平台管理员执行。

### 9.2 通知契约（`NotificationContract`）

- `NotificationEvent`：`organization_id`、`project_id`、`recipient_user_ids`、`event_type`、`title`、`content`、`resource_type`、`resource_id`、`severity (info | warning | error)`。
- 站内通知发送为 **no-throw** 语义，不得阻断主业务事务提交；出站 Webhook 必须经过 `app.core.outbound_http.GuardedTransport` 防 SSRF 校验。

---

## 10. 前后端 API 契约

1. **统一前缀**：所有业务接口挂载 `/api/v1/*`；根路径仅保留健康探针 `/healthz` 与 `/readyz`。
2. **统一错误信封**：`{"code": "ERROR_CODE", "message": "中文错误描述", "request_id": "..."}`，同时在响应头返回 `X-Request-ID`。
3. **统一分页信封**：`{"items": [...], "total": 0, "page": 1, "page_size": 20}`。
4. **类型生成**：后端导出 `frontend/openapi.json`，前端通过 `npm run gen:api` 生成 `frontend/src/api/schema.d.ts`；前端业务客户端按业务域命名（`endpoints.ts`、`testing.ts`、`aiWorkspace.ts`），禁止以开发阶段命名。
5. **路径参数规范**：统一使用 `{xxx_id}`（如 `organization_id`、`project_id`、`user_id`、`env_id`）。
