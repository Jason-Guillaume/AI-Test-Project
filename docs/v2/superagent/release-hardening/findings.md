# SuperAgent V2 缺陷复现与源码核实报告（Confirmed vs Disproved）

> **核实基线**：`feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413`  
> **原则**：逐条对照源码与实测复现确认或证伪，严禁凭猜测下结论。

## 核实汇总表

| 编号 | 阶段 | 问题描述 | 核实结论 | 源码锚点与复现证据 |
| --- | --- | --- | --- | --- |
| F-V0-1 | V0 | `get_conversation_detail()` 升序截取最早 200 条消息，长会话丢失最新消息 | **CONFIRMED（已确认）** | `backend/app/modules/agents/conversation_service.py:122` 执行 `.order_by(AgentMessage.id.asc()).limit(200)`；超过 200 条后刷新无法看到最新消息。模型上下文读取（`conversation_service.py:230-237`）使用 `order_by(AgentMessage.id.desc()).limit(24)`，确已独立。同时 `sessions_router.py:88-130` 列表接口也以 `asc` + `offset` 分页。 |
| F-V0-2 | V0 | `useConversationSession.ts` 并发请求与过期 `finally` 回调覆盖新会话状态 | **CONFIRMED（已确认）** | `frontend/src/domains/agent-workbench/hooks/useConversationSession.ts:156-161` 在 `finally` 中无条件执行 `abortRef.current = null; setStreaming(false); setStreamDraft(''); setPendingUserText('');`，且 `onToken`/`onTaskCreated`/`setLastError` 均未校验请求归属 ID；第 96-98 行 `if (detailQuery.isError && activeSessionId) setActiveSessionId(null)` 在瞬时网络错误下也会直接清空当前选中会话。 |
| F-V1-1 | V1 | 对话消息发送缺乏基于 `client_message_id` 的持久幂等与结果重放 | **CONFIRMED（已确认）** | `conversation_service.py:285-348` 与 `conversation_router.py:43-53` 仅透传 `idempotency_key` 给 `create_task`，对普通问答/澄清/流式断线重连/双标签页并发发送无持久轮次幂等保护，且无同键不同负载 `409` 拦截或轮次状态/结果查询接口。 |
| F-V1-2 | V1 | `send_conversation_message()` 中 Auto 模式触发两次 Supervisor 路由决策 | **CONFIRMED（已确认）** | `conversation_service.py:326` 先调用 `_run_session_only_supervisor()` 执行一次 Supervisor 推理与 `evaluate_server_route_policy()`，随后第 344 行调用 `TaskOrchestrator.create_task(..., mode="auto")`，进入 `intent_router.py:70-82` 的 `dispatch_auto_task()` 再次调用 `run_supervisor_turn()`，导致同一用户输入触发两次 Supervisor 模型调用与重复消息落库。 |
| F-V2-1 | V2 | `claim_approval_once()` 在外部工具执行前即标记 `status="executed"` 且缺乏操作回执与不确定态 | **CONFIRMED（已确认）** | `backend/app/modules/agents/worker_continuation.py:286-317` 在调用 `run_role` 前即写入 `approval.consumed_at` 与 `approval.status = "executed"`；若在远端副作用生效后、结果落盘前崩溃，无法区分已执行/失败/不确定态。另 `decide_worker_approval()`（第 243 行）仅过滤 `task.phase != "cancelled"`，未拦截其他终态（`completed`/`failed`/`timeout`）；续跑前未重验团队启用态、工具/MCP 策略与工具版本。 |
| F-V3-1 | V3 | 多轮工具调用估算偏低、仅在整次 `agent.run` 前单次预占，未覆盖逐请求输入与工具结果重传 | **CONFIRMED（已确认）** | `budget_ledger.py:82-86` 仅按 `(turns - 1) * min(512, permitted_out)` 估算且 `turns` 截断为 3，`est_cost` 仅计单轮输入+输出，忽略系统提示词、工具 Schema 与多轮工具结果回传；`role_runtime.py:279` 仅在整次 `agent.run` 前预留一次。 |
| F-V3-2 | V3 | 价格表估算成本在 `usage_source == "provider"` 时被错误标记为 `actual_cost_usd` / `charged_cost_usd` | **CONFIRMED（已确认）** | `worker_model.py:163`、`worker_continuation.py:325` 与 `role_runtime.py:211` 将由本地价目表算出的成本在 `usage_source == "provider"` 时记为 `actual_cost_usd` / `charged_cost_usd`，混淆“供应商实报 Token + 价目表估算成本”与“权威供应商账单成本”。 |
| F-V3-3 | V3 | 预算行锁误用 `FOR KEY SHARE` 非排他锁、过期预占丢失 `uncertain_cost_usd`、纯会话伪任务可绕过预算 | **CONFIRMED（已确认）** | `budget_ledger.py:214,286` 使用 `.with_for_update(key_share=True)`（PostgreSQL 中多个 `FOR KEY SHARE` 互不阻塞，高并发下存在竞态超卖）；第 100-125 行过期预留未将 `reserved_cost_usd` 迁入 `uncertain_cost_usd` 且 `_remaining_cost` 未扣除不确定成本；第 215-223 行与 `conversation_service.py:223` 中 `pseudo_task(id=0)` 落入 `_reserve_local`，未持久化预留且忽略成本上限与会话历史累计消耗；且全程使用 `float` 而非 `Decimal`。 |
| F-V4-1 | V4 | 全局暗色主题下 AntD 侧栏 `Menu` 及顶栏控件出现浅色底色/对比度异常 | **CONFIRMED（已确认）** | 查阅 `docs/v2/superagent/agent-usability/screenshots/chat-conversation-dark-1440.png` 实景图，切换暗色主题瞬间 CSS 变量已暗化，但 AntD 侧栏子菜单与下拉/输入控件仍呈浅色底色。待在 V4 结合 `designTokens.ts` / `ThemeProvider.tsx` / `PlatformLayout.tsx` 与浏览器实机 DOM 精确定位并修复共享令牌。 |
| F-V4-2 | V4 | API 服务是否违规挂载宿主 Docker Socket | **DISPROVED（安全基线合规）** | 核查 `docker-compose.v2.yml:32-107`：`backend`、`rq-worker`、`scheduler` 均未挂载 `/var/run/docker.sock`；`script_isolation.py` 默认拒绝未配置摘要镜像的隔离请求（`SCRIPT_SANDBOX_UNAVAILABLE`）。仍需在 V4 补充多进程 RQ 并发与 OCI 边界部署校验。 |
