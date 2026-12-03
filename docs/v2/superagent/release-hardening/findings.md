# SuperAgent V2 缺陷复现、实测新发现与源码核实报告（Confirmed vs Disproved）

> **核实基线**：`feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413`  
> **原则**：逐条对照源码与实测结果确认、证伪或修正，严禁臆断；所有在 V0–V5 真实并发与浏览器回归中额外捕获的隐藏缺陷均如实记录。

## 一、基线审计缺陷核实表

| 编号 | 阶段 | 问题描述 | 核实结论 | 源码锚点与最终处置 |
| --- | --- | --- | --- | --- |
| F-V0-1 | V0 | `get_conversation_detail()` 升序截取最早 200 条消息，长会话丢失最新消息 | **CONFIRMED（已修复）** | 原 `conversation_service.py:122` 使用 `.order_by(AgentMessage.id.asc()).limit(200)`。已在 `conversation_paging.py` 改为最新页倒序取 `limit=50` 再按时间升序返回，提供校验型 base64 `before` 游标与独立 `GET /conversations/{id}/messages`，复合索引 `ix_agent_messages_session_id_id` 支撑高效分页；模型最近 24 条窗口保持独立。 |
| F-V0-2 | V0 | `useConversationSession.ts` 并发请求与过期 `finally` 回调覆盖新会话状态 | **CONFIRMED（已修复）** | 原 `useConversationSession.ts` 无请求归属令牌，切页后迟到回调覆盖新会话，且瞬时错误清空选中会话。已引入不可变 `RequestOwnershipToken`、拆分 `useConversationHistory.ts` 与 `conversationStateHelpers.ts`，按 `(projectId, scopeKey, sessionId)` 保留草稿，仅对 403/404 重置会话。 |
| F-V1-1 | V1 | 对话消息发送缺乏基于 `client_message_id` 的持久幂等与结果重放 | **CONFIRMED（已修复）** | 已在 `conversation_turns.py` 落地基于唯一约束 `uq_sa_idempotency_scope` 的原子轮次状态机、规范化 SHA-256 负载指纹、同键异载荷 `409 IDEMPOTENCY_CONFLICT`、并发标签页 `409 CONVERSATION_TURN_IN_PROGRESS`、`event: accepted` 事件及 `GET .../turns/{client_message_id}` 快照恢复端点。 |
| F-V1-2 | V1 | `send_conversation_message()` 中 Auto 模式触发两次 Supervisor 路由决策 | **CONFIRMED（已修复）** | 原先在 `conversation_service.py` 与 `intent_router.py` 各调用一次 Supervisor。现引入服务端内部类型契约 `ValidatedRouteHandoff`（绑定 actor/project/session/user_message_id/context_fingerprint/team_version/policy_fingerprint），外部 HTTP 无法伪造，实测 Auto 澄清+委派全链路仅调用 2 次 Supervisor（每轮 1 次）。 |
| F-V2-1 | V2 | `claim_approval_once()` 在外部工具执行前即标记 `status="executed"` 且缺乏操作回执与不确定态 | **CONFIRMED（已修复）** | 已新增 `approval_execution.py`，严格分离 `approved -> executing -> executed / failed / uncertain -> resumed`；通过 `operation_id + claim_token` 租约围栏与同事务原子回执落盘确保先落回执再继续模型；失败闭环重验角色/团队/Agent/工具/MCP/版本/试次/非终态；崩溃续跑经 `DeferredToolResults(calls=...)` 复用回执零重复执行；外部结果不明时进入 `uncertain` 并提供人工核对/升级。 |
| F-V3-1 | V3 | 多轮工具调用仅在整次 `agent.run` 前单次预占，未覆盖逐请求输入与工具结果重传 | **CONFIRMED（已修复）** | 新增 `BudgetEnforcingModel(WrapperModel)`（`budget_wrapper.py`），在每次 `request` / `request_stream` 前按完整消息历史 + 工具结果 + 工具 Schema 实时估算、独立递增 `request_seq` 原子预留并钳制 `max_tokens`，单次请求完成后即刻核销。 |
| F-V3-2 | V3 | 价格表估算成本在 `usage_source == "provider"` 时被错误标记为 `actual_cost_usd` | **CONFIRMED（已修复）** | 全链路迁移至 `Decimal`（量化 `1e-6 USD`），明确分离 `estimated_cost_usd`（平台价目估算）与 `actual_billed_cost_usd`（仅供应商返回权威计费字段时赋值，否则为 `None`），前端执行监控与诊断面板明确展示「价目估算成本」与「权威账单成本（供应商未提供）」。 |
| F-V3-3 | V3 | 预算行锁并发语义、过期预占丢失 `uncertain_cost_usd`、纯会话伪任务可绕过预算 | **PARTIALLY CONFIRMED & CORRECTED（已修复并纠正锁语义）** | **确认并修复**：过期预占原未将 `reserved_cost_usd` 计入 `uncertain_cost_usd`、纯会话 `pseudo_task(id=0)` 落入 `_reserve_local` 绕过数据库持久化与严格成本限额、且使用 `float`。均已修复（纯会话写入 `SuperAgentBudgetReservation(session_id=...)` 与 `AgentSession.task_state_json["budget_ledger"]`）。<br>**PostgreSQL 锁语义勘误**：通过 SQLAlchemy 2.x PostgreSQL 方言编译实测证实，`with_for_update(key_share=True)` 生成的是 **`SELECT ... FOR NO KEY UPDATE`**（而非 `FOR KEY SHARE`），在 PostgreSQL 16 中两个 `FOR NO KEY UPDATE` **严格互斥**（可防并发超卖），且**不与子表外键插入自动获取的 `FOR KEY SHARE` 锁冲突**；改用 `FOR UPDATE` 反而在外层事务写入 `job_events`/`superagent_events` 后引发同线程自死锁。因此最终采用 `FOR NO KEY UPDATE` 并由 3 线程并发竞争测试实证零超支且零死锁。 |
| F-V4-1 | V4 | 全局暗色主题下 AntD 侧栏 `Menu` 及顶栏控件呈浅色背景与低对比度 | **CONFIRMED（已修复）** | 根因包括两方面：`designTokens.ts` 缺失 `colorBgBase`/`colorTextBase` 及完整 `Menu`（含 `dark*`）/ `Select` / `Input` 组件令牌，且 `PlatformLayout.tsx` 未向 `<Menu>` 传入 `theme={mode}`；同时旧测试点击切换主题后未等待过渡稳定即截图。修复后经 Playwright 计算 RGB 断言与 1440/1024px 实景截图验证全部呈一致暗色高对比度。 |
| F-V4-2 | V4 | API 服务是否违规挂载宿主 Docker Socket | **DISPROVED（安全基线合规）** | `docker-compose.v2.yml` 中 `backend`、`rq-worker`、`scheduler`、`frontend` 均未挂载 `/var/run/docker.sock`；`script_isolation.py` 默认关闭（`SCRIPT_SANDBOX_UNAVAILABLE`），仅接受 `@sha256:...` 不可变摘要镜像。已在 `test_superagent_rq_and_oci_safeguards.py` 中固化自动化防线与真实 OCI 超时强杀零残留测试。 |

## 二、V2–V5 真实并发与浏览器回归中新捕获的隐藏缺陷

| 编号 | 捕获环节 | 缺陷根因 | 修复方案与验证 |
| --- | --- | --- | --- |
| N-1 | V2 真实事务回归 | `execute_platform_tool` 在外层 `deps.db` 写入 `ToolExecutionLog(approval_id=...)`（未提交，持 `FOR KEY SHARE`）后，`record_approval_execution_receipt` 另起 `SessionLocal()` 对同一 `AgentApproval` 行执行 `FOR UPDATE` 导致同线程自死锁。 | `record_approval_execution_receipt` 支持复用调用方 `db=deps.db`，将工具审计日志与审批执行回执在同一事务原子提交。 |
| N-2 | V4 双真实 RQ 进程测试 | `execute_workspace_job` 在校验 `job.worker_id == claim` 之前就抢占 `pg_try_advisory_lock`，导致并发到达的过期 `stale_claim` 短暂持锁并使合法租约误判返回 `already_running`。 | 在 `workspace_dispatch.py` 中前置只读 `claim` 过滤（无效租约直接返回 `stale_claim` 不抢锁），获取咨询锁后仍保留 `_get_dispatch` 强校验。 |
| N-3 | V5 真实 Playwright 回归（React 18 StrictMode） | `useConversationSession.ts` 与 `useConversationHistory.ts` 的 `useEffect` 仅在 cleanup 将 `unmountedRef.current = true`，在 React 18 StrictMode 双挂载下未于 setup 重置为 `false`，导致新建会话流式发送与「加载更早消息」结果被误判为已卸载而静默丢弃。 | 两处 `useEffect` 均在 setup 显式重置 `unmountedRef.current = false`；同步修复 `useConversationSession.ts` `catch` 分支对新建会话 `sid` 的闭包引用。 |
| N-4 | V5 真实 Playwright 流式问答回归 | `BudgetEnforcingModel.request_stream` 中将 Pydantic AI 2.77.0 的 `StreamedResponse.usage` 属性当作方法调用（`response_stream.usage()`），引发 `TypeError: 'RequestUsage' object is not callable` 并触发降级报错。 | 改为 `raw_usage = response_stream.usage; usage = raw_usage() if callable(raw_usage) else raw_usage`，5/5 Playwright 用例与 103/103 后端测试全通过。 |
| N-5 | V5 全量 `pytest` 回归 | `conversation_service.py` 更新 `sess.page_context_json` 未提交即调用 `run_role`，以及 `supervisor_service.py` 跨模型调用持有 `AgentSession` 行锁，叠加 `budget_ledger.py` 使用 `FOR UPDATE` 与子表外键 `FOR KEY SHARE` 冲突导致自死锁。 | `conversation_service.py` 在模型调用前提交 `page_context_json`；`supervisor_service.py` 移除跨 LLM 调用的 `with_for_update`；`budget_ledger.py` 明确仅在 `not task.id` 时锁会话且统一采用 PostgreSQL `FOR NO KEY UPDATE`（`key_share=True`）。 |

## 三、P4 边界可靠性专项复现与定向加固台账（基线 `6cf244f` 后续）

| 编号 | 核查项 | 复现结论 | 实证复现结果与最终加固 |
| --- | --- | --- | --- |
| P4-A | `conversation_turns.py` 180s 租约过期后迟到旧尝试覆盖新尝试完成结果并写入重复助手消息 | **CONFIRMED（已实证复现并修复）** | 复现脚本实测：`assistant_count=2, final_turn_reply=STALE_ATTEMPT_1_REPLY`（迟到旧尝试不仅写入第 2 条助手消息，还覆盖了新尝试提交的权威结果）。已在 `conversation_turns.py`、`conversation_recovery.py`、`conversation_service.py`、`conversation_router.py` 引入 `attempt_epoch` / `attempt_token` 行锁 CAS 围栏、流式租约心跳续期与失锁即时中止（返回 `CONVERSATION_TURN_STALE`），零新增数据表；回归测试 `test_turn_lease_expiry_fences_stale_completion_and_late_failure` 全通过。 |
| P4-B1 | `conversation_service.py` 派生任务幂等键 `f"turn:{client_message_id}"[:80]` 缺失会话作用域与 80 字符截断碰撞 | **CONFIRMED（源码核实并修复）** | 原实现缺少 `session_id` 且直接前缀截断 80 字符，同项目不同会话复用同一 `client_message_id` 或共享长前缀时触发 `409 IDEMPOTENCY_CONFLICT`。已改为 `build_turn_task_idempotency_key(session_id, client_message_id)`（`turn:s{session_id}:{sha256[:40]}`），回归验证跨会话与超长前缀零碰撞。 |
| P4-B2 | 助手消息提交后或任务创建后、`complete_conversation_turn` 提交前崩溃导致重试重复调模型与写重复消息 | **CONFIRMED（已实证复现并修复）** | 复现脚本实测：`llm_calls=2, assistant_count=2`。已在同事务写入恢复检查点（`assistant_message_id`、`checkpoint_kind`、`checkpoint_routing`），重试时经 `recover_committed_turn_outcome()` 直接复用已提交任务与助手消息（待交接路径重验权限与上下文策略），回归验证两类崩溃窗口均 1 次模型调用、1 条消息、1 个任务。 |
| P4-C | 外部审批回执、不确定态对账、预算租约续期与过期延迟核销、估算/账单成本隔离 | **VERIFIED（既有 V2/V3 机制有效并补齐回归）** | 核实 `approval_execution.py`、`worker_continuation.py`、`budget_ledger.py` 与 `budget_wrapper.py` 防线有效，新增 `test_budget_lease_renewal_delayed_settlement_and_billed_cost_separation` 覆盖租约续期、过期后延迟核销拒收（`False`）、`uncertain_*` 留痕与 `actual_billed_cost_usd=None` 诚实隔离。 |
