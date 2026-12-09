# F1 — Agent 断线恢复与历史活动验收报告（Reconnect Acceptance）

## 1. 接入能力核对

- **前端新增/改造文件**：
  - `frontend/src/domains/agent-workbench/api/conversationReconnectApi.ts`
  - `frontend/src/domains/agent-workbench/hooks/useConversationTurnEvents.ts`
  - `frontend/src/domains/agent-workbench/hooks/useConversationSession.ts`
  - `frontend/src/domains/agent-workbench/api/sseActivityReducer.ts`
  - `frontend/src/domains/agent-workbench/components/ConversationMessageStream.tsx`
  - `frontend/src/domains/agent-workbench/components/ConversationComposer.tsx`
  - `frontend/src/domains/agent-workbench/pages/TaskComposerPage.tsx`
  - `frontend/src/shared/components/SuperAgentPanel.tsx`

- **已实际接入后端能力**：
  1. 会话轮次状态查询：`GET /projects/{pid}/superagent/conversations/{sid}/turns/{cid}`
  2. 会话与轮次历史活动查询：`GET .../conversations/{sid}/events` & `GET .../turns/{cid}/events`
  3. 游标断线重连 SSE：`GET .../turns/{cid}/events/stream`（携带 `after_id` Query 与 `Last-Event-ID` Header）
  4. 游标过期快照恢复：消费 `cursor.expired` 清空旧状态并按 `turn.snapshot` 权威快照恢复草稿与阶段
  5. 显式取消轮次：`POST .../turns/{cid}/cancel`（仅由用户点击「停止回复」触发；切换会话与卸载仅关闭本地观察流 `AbortController.abort()`，不取消后端执行）

## 2. 异常恢复与防重复边界验证

| 场景 | 验证方式 | 结果 |
| --- | --- | --- |
| 刷新页面恢复运行中会话 / 切换会话不取消后台 | `useConversationTurnEvents` 通过 `GET .../events` 发现活跃轮次并接入 `GET .../events/stream`，不重发 `POST /messages/stream` | PASS（前端单测 + 后端 `test_conversation_e0_e3.py`） |
| 网络中断自动重连与 `event_id` 去重 | `attachToTurn` 有界退避重试（最多 3 次）+ `reduceLiveActivityDedup` 去重工具/技能/委派事件 | PASS（`sseActivityReducer.test.mjs` 10/10） |
| 进程异常退出、租约过期与多进程对账 | 后端 `reconcile_expired_turn_record(allow_single_takeover=False)` 收敛为终态或返回 `TURN_LEASE_EXPIRED_RECONCILED`；前端 `ConversationComposer` 明确展示中断状态并引导核对已产生结果，不自动重跑带外部副作用的工具 | PASS（`test_conversation_e0_e3.py` + `test_superagent_turn_fencing_and_recovery.py` 8/8） |
| 历史会话展示 Tool / Skill / MCP / 委派活动 | `buildHistoricalActivitiesByMessage` 按 `turn_id -> assistant_message_id` 聚合，主 AI 工作台与业务页侧栏 `SuperAgentPanel` 均透传渲染 | PASS（Chromium 实测截图 `screenshots/01-agent-stream-and-history-activities.png`） |
