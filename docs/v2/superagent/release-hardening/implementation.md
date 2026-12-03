# SuperAgent V2 可靠性加固 — 架构实现、迁移与兼容性说明

- **分支**：`feature/v2-superagent-release-hardening`
- **基线**：`feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413`
- **提交序列**：
  - `47d8a99` — V0：长会话最新页游标分页、请求归属防护及可靠性持久化迁移
  - `bbb3804` — V1：消息级幂等状态机、轮次快照恢复与 Auto 单次路由交接
  - `6bfc1fb` — V2：审批消费、工具执行回执、不确定态与故障注入安全续跑
  - `b3e42fb` — V3：逐请求预算预占、Decimal 成本口径与分布式租约一致性
  - `e944266` — V4：暗色主题修复、审批与成本透明态及多进程 RQ 租约前置校验
  - `9e90254` — V5：全量回归修复（流式用量、StrictMode、PG 行锁死锁、OpenAPI 同步与 Playwright 验收）

## 1. 核心架构变更摘要

### V0 — 长会话分页与前端并发隔离
- **后端**：新增 `backend/app/modules/agents/conversation_paging.py`，将 `GET /conversations/{id}` 改为最新页默认加载（`limit=50`、升序返回供 UI 渲染），新增 `GET /conversations/{id}/messages?before=&limit=` 与 base64 游标编码/校验（非法游标稳定返回 `422`），保持模型最近 24 条上下文读取与 UI 展示分页解耦。
- **前端**：拆分 `useConversationHistory.ts`、`conversationStateHelpers.ts` 与 `ConversationInlineRequests.tsx`，为 `useConversationSession.ts` 引入不可变 `RequestOwnershipToken`、按 `(projectId, scopeKey, sessionId)` 持久化草稿、滚动锚点保持与 `403/404` 对比瞬时网络故障的严格分离。

### V1 — 消息级幂等与单次 Auto 路由交接
- **后端**：新增 `backend/app/modules/agents/conversation_turns.py`，在模型调用前原子写入用户消息与 `SuperAgentIdempotencyRecord`（唯一约束 `uq_sa_idempotency_scope`），计算规范化 SHA-256 负载指纹：同键同载荷返回历史/进行中快照，同键异载荷返回 `409 IDEMPOTENCY_CONFLICT`，同会话不同消息并发返回 `409 CONVERSATION_TURN_IN_PROGRESS`。
- **路由交接**：新增服务端内部对象 `ValidatedRouteHandoff`，绑定用户/项目/会话/消息 ID/上下文指纹/团队版本/策略指纹；`intent_router.py` 校验通过后直接复用本次 Supervisor 决策与回复，彻底消除 Auto 模式双重路由调用。
- **状态恢复**：SSE 流新增 `event: accepted`，并提供 `GET /conversations/{id}/turns/{client_message_id}`；前端在流中断时自动查询轮次快照恢复结果。

### V2 — 审批消费、工具执行回执与不确定态
- **后端**：新增 `backend/app/modules/agents/approval_execution.py`，将审批执行拆分为 `approved -> executing -> executed / failed / uncertain -> resumed`；领取执行时分配持久 `operation_id` 与 `claim_token` 租约围栏。
- **回执先于续跑**：`toolset_builder.py` 在执行高风险平台/MCP 工具时，先查已持久回执直接复用，执行成功立即在同事务提交 `execution_result` + `receipt_json` + `ToolExecutionLog(operation_id=...)`；模糊网络/超时错误标记为 `uncertain` 并抛出 `UncertainToolOutcomeError`，挂起任务等待人工核对确认或升级，禁止盲目重试。
- **崩溃安全续跑**：`worker_continuation.py` 使用 Pydantic AI `DeferredToolResults(calls=..., approvals=..., metadata=...)`，在回执落盘后崩溃恢复时直接向模型喂回已持久回执，保证外部工具零重复执行；重验角色、团队启用态、Agent、工具/MCP 策略、版本、试次与任务非终态。

### V3 — 逐请求预算预占与 Decimal 精确账本
- **后端**：新增 `backend/app/modules/agents/budget_wrapper.py`（`BudgetEnforcingModel(WrapperModel)`）与 `backend/app/modules/agents/budget_pricing.py`，在每一次模型 `request` / `request_stream` 调用前按完整消息历史 + 工具结果 + 工具 Schema 估算输入、以 `Decimal(1e-6)` 量化成本、获取独立递增 `request_seq` 预留记录并钳制 `max_tokens`。
- **锁与一致性**：`budget_ledger.py` 使用 PostgreSQL `FOR NO KEY UPDATE`（SQLAlchemy `with_for_update(key_share=True)`）对 `SuperAgentTask`（任务态）与 `AgentSession`（纯会话态）进行并发互斥预留与核销，既消除高并发超支与纯会话伪任务绕过，又避免与子表外键插入持有的 `FOR KEY SHARE` 发生自死锁；过期预占同时保留 `uncertain_tokens` 与 `uncertain_cost_usd`；通过 `lease_token` 围栏防延迟重复核销。
- **账单诚实口径**：`estimated_cost_usd` 表示平台价目表估算，`actual_billed_cost_usd` 仅在供应商响应提供权威计费字段时赋值，否则恒为 `None`；严格成本限额下未知单价模型 fail-closed（`402 PRICING_UNKNOWN_BLOCKED`），显式免费模型（`free`）正常放行。

### V4 — 暗色主题修复、可靠性交互与多进程/OCI 验证
- **全局暗色主题**：补齐 `frontend/src/app/designTokens.ts` 的 `colorBgBase`/`colorTextBase` 与完整 `Menu`（浅/暗全量令牌）、`Select`、`Input` 令牌，在 `PlatformLayout.tsx` 传入 `theme={mode}`，并在 `index.css` 兜底 `.atp-sidebar .ant-menu-sub.ant-menu-inline`。
- **定向交互打磨**：`ConversationComposer.tsx` 展示 `accepted`/`running`/`reconnecting` 轻量标签并映射预算/未定价/并发冲突可读错误；`ConversationInlineRequests.tsx`、`SupervisorChatPane.tsx`、`HumanRequestCard.tsx`、`ApprovalCardList.tsx` 完整呈现四态与不确定结果人工对账（禁盲目重试）；新增 `TaskUsageSummaryCard.tsx` 在执行监控与诊断面板分离展示已消耗/预留/不确定/价目估算/权威账单（未提供）。
- **多进程 RQ 加固**：`workspace_dispatch.py` 中 `execute_workspace_job` 前置只读 `claim` 过滤，防止并发过期租约抢占 `pg_try_advisory_lock` 短暂阻塞合法租约。

## 2. 数据库迁移与回滚方案

- **迁移文件**：`backend/alembic/versions/add_superagent_reliability_columns.py`
  - `revision = "add_superagent_reliability_cols"`
  - `down_revision = "add_superagent_closure"`
  - **表数量不变**：仅在现有表追加必要字段与索引，严格维持全平台 **91 表治理基线**（未改动任何既有已发布迁移文件）：
    - `agent_messages`：新增复合索引 `ix_agent_messages_session_id_id (session_id, id)`
    - `superagent_idempotency_records`：新增 `status`、`lease_expires_at`
    - `agent_approvals`：新增 `operation_id`、`claim_token`、`claim_expires_at`、`receipt_json`、`reconciled_by`、`reconciled_at`
    - `tool_execution_logs`：新增 `operation_id`
    - `superagent_budget_reservations`：新增 `session_id`、`pricing_version`、`pricing_source`、`currency`、`request_seq`、`input_tokens`、`output_tokens`、`cached_tokens`、`reasoning_tokens`、`estimated_cost_usd`、`actual_billed_cost_usd`、`lease_token`
- **升级与回滚命令**：
  - 升级：`cd backend && .venv/bin/alembic upgrade head`
  - 单步回滚：`cd backend && .venv/bin/alembic downgrade add_superagent_closure`
  - 实测验证：已在空库执行 `upgrade head -> downgrade -1 -> upgrade head` 全闭环并通过 `quality_gate.py` 第 9 项门禁。

## 3. API 契约与向后兼容性矩阵

| 端点 / 字段 | 变更类型 | 兼容性说明 |
| --- | --- | --- |
| `GET /api/v1/projects/{project_id}/superagent/conversations/{session_id}` | 向后兼容扩展 | 新增可选查询参数 `before`、`limit`（默认 50）；响应新增 `has_more`、`next_before_cursor`、`total_messages` |
| `GET /api/v1/projects/{project_id}/superagent/conversations/{session_id}/messages` | 新增端点 | 独立游标历史分页端点，支持 `before`（非法返回 `422`）与 `limit` |
| `POST /api/v1/projects/{project_id}/superagent/conversations/{session_id}/messages/stream` | 向后兼容扩展 | 请求体新增可选 `client_message_id`；SSE 新增 `event: accepted`；预检冲突返回 `409` |
| `GET /api/v1/projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}` | 新增端点 | 按 `client_message_id` 查询轮次阶段与已完成结果快照，支撑断线恢复 |
| `POST /api/v1/projects/{project_id}/superagent/inbox/{request_id}/respond` | 向后兼容扩展 | 保留原有 `approve`/`reject`/`submit`，新增不确定审批响应中识别 `response_json.reconciliation`（`confirmed_succeeded` / `confirmed_failed` / `escalated`） |
| `frontend/openapi.json` & `frontend/src/api/schema.d.ts` | 已同步 | 已由实时 FastAPI `app.openapi()` 导出并经 `npm run gen:api` 生成，通过 OpenAPI 契约一致性门禁 |
