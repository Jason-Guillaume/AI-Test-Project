# AI-Test-Project Agent 核心运行时与 AI 能力治理重构交付报告

- **分支与 Worktree**：`refactor/agent-runtime`（基于 `rebuild/v2` `229d859`，独立 Worktree `/Users/a1/Desktop/ai-test-project-agent-runtime`）
- **职责范围**：后端 `backend/app/modules/agents/`、Alembic 迁移 `0004_agent_runtime_governance`、依赖清单与后端自动化测试（未越界修改前端或其他后端领域）。
- **硬性红线核验**：
  - 唯一 Agent Runtime 框架：**Pydantic AI (`pydantic-ai-slim[openai,anthropic]` 2.77.0)**；
  - **零 LangGraph**：`importlib.util.find_spec("langgraph") is None`，源码与 `requirements.txt` 零直接/间接依赖；
  - **零 ARTEX 受限源码复制**：仅参考其产品交互与能力治理思路（AGPL-3.0 禁止复制源码）；
  - **不开发模型评测/Benchmark/AI 质量评测中心**。

---

## 一、开源体系调研与源码/SDK 集成证据

| 能力域 | 实现方式 | 来源仓库 / 规范 | 实测版本 / 许可证 | 采用的原生能力 |
| --- | --- | --- | --- | --- |
| Agent Runtime | `SDK_INTEGRATION` | `https://github.com/pydantic/pydantic-ai` | `pydantic-ai-slim[openai,anthropic]==2.77.0` (MIT) | `Agent`、`FunctionToolset`、`Tool.from_schema`、`ModelMessagesTypeAdapter`、`DeferredToolRequests` / `DeferredToolResults` / `ApprovalRequired` / `ToolApproved` / `ToolDenied`、`Agent.iter()` 真流式、`RunUsage`、`UsageLimits`、`ModelSettings`、`OpenAIChatModel`、`AnthropicModel` |
| MCP 协议接入 | `SDK_INTEGRATION` | `https://github.com/modelcontextprotocol/python-sdk` | `mcp==2.3.0` (MIT) | `ClientSession`、`StdioServerParameters`、`stdio_client`、`streamable_http_client`、工具发现与 `inputSchema` 参数校验 |
| 可观测追踪 | `SDK_INTEGRATION` | OpenTelemetry + `https://github.com/langfuse/langfuse` | `opentelemetry-api==1.45.2` (Apache-2.0)、`langfuse==5.2.0` (MIT) | `opentelemetry.trace.get_tracer` Span 埋点 + `TraceRecorder` 无密钥自动 no-op |
| 文件型 Skill | 规范遵循 + `CUSTOM_REQUIRED` | Agent Skills 开放规范 (`SKILL.md` + `references/` + `resources/`) | — | YAML Frontmatter 解析、轻量索引 + 按需加载、附带脚本强制 `executable=False` |
| 产品与能力治理参考 | 仅参考设计 | `https://github.com/RuoJi6/ARTEX` | AGPL-3.0（**严禁复制源码**） | 仅参考工作台会话/审批卡片/工具治理交互形态，100% 独立实现 |

---

## 二、模块职责拆分（无阶段化命名与超长聚合文件）

```text
backend/app/modules/agents/
├── models.py                  # 9 张 Agent 领域 ORM 表（含供应商与工具审计日志）
├── schemas.py                 # Pydantic v2 请求/响应契约
├── model_center.py            # 供应商管理、模型发现、OpenAI/Anthropic 适配、路由降级、错误分类、真实/估算 Token 成本统计
├── context_manager.py         # ModelMessagesTypeAdapter 原生历史持久化、多维预算规划、长会话摘要压缩与任务状态保留
├── skill_manager.py           # 开放规范 SKILL.md 解析、参考文档、脚本禁执行、按需加载、角色权限与导入导出
├── local_pipeline_contract.py # 对接 Agent 02 本地流水线公共契约（授权工作区防穿越、命令白名单、零外部 CI）
├── tool_registry.py           # 27 个平台原生工具注册与治理（100% 委托现有公开业务服务 + ToolExecutionLog 审计）
├── mcp_manager.py             # 官方 MCP SDK 管理（stdio 安全拦截 / Streamable HTTP / 工具启停 / Schema 校验）
├── approval_service.py        # Pydantic AI Deferred Tools 审批、防参数篡改、防重放消费、重新申请与会话恢复
├── presets.py                 # 8 个测试工程业务 Agent 配置（共享唯一 Runtime）
├── runtime.py                 # 原生 Pydantic AI Runtime（agent.iter() 真流式 SSE、结构化输出、取消与长任务 Job）
├── service.py                 # 门面服务与 AI 测试用例生成审核入库闭环
├── tools.py                   # 兼容导出层
└── router.py                  # REST + 实时 SSE 路由
```

---

## 三、API 契约清单（前缀 `/api/v1`）

### 3.1 模型管理中心
- `GET /organizations/{organization_id}/model-providers`：查询供应商列表（API Key 脱敏）
- `POST /organizations/{organization_id}/model-providers`：创建供应商（OpenAI Compatible / Anthropic / test_double）
- `PATCH /organizations/{organization_id}/model-providers/{provider_id}`：更新供应商配置
- `POST /organizations/{organization_id}/model-providers/{provider_id}/discover`：真实调用供应商 `/models` 发现模型
- `GET /organizations/{organization_id}/models?model_kind=chat|embedding|rerank`：查询模型配置
- `POST /organizations/{organization_id}/models`：创建模型配置（含上下文窗口、最大输出 Token、推理参数、路由标签与降级模型）
- `PATCH /organizations/{organization_id}/models/{model_id}`：更新模型配置
- `POST /organizations/{organization_id}/models/{model_id}/toggle?is_active=true|false`：模型启停
- `POST /organizations/{organization_id}/models/{model_id}/test`：真实连通性探测（返回 `ok` 与标准 `error_category`）

### 3.2 Agent、工具、Skill 与 MCP
- `GET /projects/{project_id}/agents`：获取 8 个业务测试工程 Agent（幂等初始化）
- `POST /projects/{project_id}/agents` · `PATCH /projects/{project_id}/agents/{agent_id}`：创建/更新 Agent 配置与版本
- `GET /projects/{project_id}/tools`：查询平台统一工具目录（含 JSON Schema、返回契约、权限、副作用、审批规则与超时）
- `GET /projects/{project_id}/tool-logs`：查询工具执行审计日志（覆盖平台工具与 MCP 工具）
- `GET/POST /projects/{project_id}/skills` · `PATCH /projects/{project_id}/skills/{skill_id}`：Skill CRUD 与版本/启停管理
- `POST /projects/{project_id}/skills/import-local` · `GET /projects/{project_id}/skills/export` · `POST /projects/{project_id}/skills/import`：导入导出
- `GET/POST /projects/{project_id}/mcp-servers` · `PATCH /projects/{project_id}/mcp-servers/{server_id}`：MCP Server 管理
- `POST /projects/{project_id}/mcp-servers/{server_id}/discover`：官方 SDK 连通性检查与工具发现
- `POST /projects/{project_id}/mcp-servers/{server_id}/tools/toggle`：单工具启停

### 3.3 会话、实时 SSE 与人工审批恢复
- `GET/POST /projects/{project_id}/agent-sessions`：会话创建与查询
- `GET /projects/{project_id}/agent-sessions/{session_id}/messages` · `.../messages/page`：消息读取与分页查询
- `POST /projects/{project_id}/agent-sessions/{session_id}/chat`：非流式多轮对话（支持结构化输出与 `submit_as_job`）
- `POST /projects/{project_id}/agent-sessions/{session_id}/stream`：真流式 SSE（事件：`meta` / `tool_call` / `tool_result` / `approval_required` / `delta` / `usage` / `done` / `error`）
- `POST /projects/{project_id}/agent-sessions/{session_id}/cancel|archive|restore`：取消、归档与恢复
- `GET /projects/{project_id}/agent-approvals`：审批单列表（自动刷新过期状态）
- `POST /projects/{project_id}/agent-approvals/{approval_id}/decide`：批准/拒绝单次工具执行
- `POST /projects/{project_id}/agent-approvals/{approval_id}/resume`：通过 Pydantic AI `DeferredToolResults` 批准/拒绝并恢复原会话
- `POST /projects/{project_id}/agent-approvals/{approval_id}/reapply`：对过期/拒绝审批重新发起申请

---

## 四、数据库变更提案（`0004_agent_runtime_governance`）

- **基准版本**：`0003_p4_p5_ai` → `0004_agent_runtime_governance`（支持完整 `downgrade()` 回滚）
- **新增表（2 张）**：
  1. `model_providers`：组织级模型供应商配置、加密凭据与探测状态；
  2. `tool_execution_logs`：平台工具与 MCP 工具统一执行审计日志（含耗时、状态、脱敏参数、关联会话/审批/Trace ID）。
- **扩展表（7 张，向后兼容带默认值）**：
  - `model_configs`：新增 `provider_id`、`model_kind`、`context_window`、`max_output_tokens`、`top_p`、`routing_tags`、`total_input_tokens`、`total_output_tokens`、`estimated_tokens_used`、`last_health_status`、`last_tested_at`；
  - `agent_configs`：新增 `version`、`output_reserve_tokens`；
  - `agent_skills`：新增 `resources_json`、`allowed_roles`；
  - `mcp_servers`：新增 `args_json`、`env_keys_json`、`disabled_tools`、`required_role`、`allow_command_execution`、`last_error`；
  - `agent_sessions`：新增 `context_summary`、`task_state_json`、`pydantic_messages_json`、`total_input_tokens`、`total_output_tokens`、`usage_source`；
  - `agent_messages`：新增 `message_parts_json`、`input_tokens`、`output_tokens`、`usage_source`；
  - `agent_approvals`：新增 `tool_call_id`、`decision_note`、`consumed_at`。
- **物理表总数核验**：PostgreSQL `information_schema.tables` 共 **55 张表**（与 ORM `Base.metadata` 100% 一致，位于 V2 40–60 张表预算内）。

---

## 五、测试报告与验收说明

- **实际测试命令**：
  ```bash
  cd backend
  TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_agent_runtime_test" \
    .venv/bin/python -m pytest tests/ -q
  ```
- **实测结果**：**`17 passed in 27.57s`**（0 failed, 0 skipped），覆盖 `test_01`～`test_06` 全部基线、RBAC、P2-P5 闭环、数据库治理（55 张物理表与 ORM 100% 一致）以及本次新增的 Agent 运行时与 AI 能力治理全量测试。
- **测试环境**：独立隔离库 `testplatform_v2_agent_runtime_test`（PostgreSQL 16 + pgvector，端口 5433），采用受控 `test_double` + 本地真实 HTTP 供应商桩验证，严禁伪造外部模型调用或工具成功状态。
- **未覆盖项与后续联调条件**：真实公网 OpenAI / Anthropic 线上付费密钥调用需在部署环境配置真实 API Key 后做冒烟验证；本地流水线适配器已按 `LocalPipelineContract` 协议解耦，待 Agent 02 合入 `app.modules.local_execution.contract` 后可无缝自动委托。
