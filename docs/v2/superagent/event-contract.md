# 持久化 SSE 实时事件流与断线重连契约

## 本轮整改

Supervisor 流式请求中的 delta 为临时文本。completed 在会话写入提交后发送，工作台原有任务 SSE 游标继续用来重放持久事件。

需要评审的 Worker 在接受前发出 `worker.progress`，阶段为 `review_pending`。只有评审接受后才发出 `worker.completed`。下游完成判定同时要求 Worker 阶段为 `completed` 且对应 Job 状态为 `succeeded`。

## 1. 持久化与游标模型

所有 SuperAgent 任务与会话实时事件均在服务端写入 PostgreSQL `superagent_events` 表（并在关联底层作业时同步写入 `job_events`），每条事件拥有全局单调自增整数主键 `id` 作为唯一事件游标：
- **SSE 帧格式**：
  ```text
  id: 1042
  event: worker.started
  data: {"event_id":1042,"event_type":"worker.started","project_id":1,"task_id":18,"session_id":9,"worker_run_id":31,"job_id":55,"trace_id":"...","timestamp":"2026-12-02T10:30:00Z","payload":{...}}
  ```
- **订阅端点**：
  - `GET /api/v1/projects/{project_id}/superagent/tasks/{task_id}/events/stream?after_id=0`（同时支持标准 HTTP `Last-Event-ID` 请求头，二者取较大值）
  - `GET /api/v1/projects/{project_id}/superagent/tasks/{task_id}/events?after_id=0&limit=200`（分页补偿拉取）
  - `GET /api/v1/projects/{project_id}/jobs/{job_id}/events/stream?after_id=0`（同步升级读取 `Last-Event-ID`）

## 2. 强制保留的八大事件家族

| 事件家族 | 规范事件名 | 关键 Payload 字段 |
| --- | --- | --- |
| **会话消息** | `session.message.delta`, `session.message.completed` | `session_id, message_id, role, delta / content, model_used, usage` |
| **任务生命周期** | `task.created`, `task.plan.generated`, `task.plan.updated`, `task.started`, `task.completed`, `task.failed`, `task.cancelled` | `task_id, plan_version, phase, status_reason, completed_nodes, total_nodes` |
| **Worker 运行** | `worker.queued`, `worker.started`, `worker.progress`, `worker.completed`, `worker.failed`, `worker.retrying`, `worker.cancelled` | `worker_run_id, node_key, role_template, attempt_no, model_used, provider, phase, status_reason, started_at, finished_at` |
| **工具调用** | `tool.started`, `tool.completed`, `tool.failed` | `tool_name, tool_source, args_summary（已脱敏）, duration_ms, error_message` |
| **人工补充输入** | `human.input.required`, `human.input.submitted` | `request_id, request_type, worker_run_id, title, blocked_nodes, continuing_nodes` |
| **高风险审批** | `approval.required`, `approval.approved`, `approval.rejected` | `approval_id, request_id, tool_name, target_env, risk_level, scope_version, impact_summary` |
| **结构化产物** | `artifact.created`, `artifact.updated`, `artifact.reviewed`, `artifact.committed` | `artifact_id, artifact_type, revision_no, review_status, committed_refs` |
| **用量与成本** | `usage.updated` | `input_tokens, output_tokens, total_tokens, estimated_tokens, actual_cost_usd, estimated_cost_usd, usage_source` |

> 另包含辅助状态确认事件：`task.pause_requested`、`task.paused`、`task.resumed`、`worker.paused`，保证暂停/恢复控制栏始终诚实反映后端确认状态。

## 3. 断线重连、快照对账与订阅安全边界

1. **订阅权限隔离**：流连接建立前必须通过 `resolve_project_context(db, auth, project_id, min_role="viewer")`，并验证 `task.project_id == project_id` 及任务归属可见性（创建者或项目 `owner`/管理员可见）；越权一律返回 `404`。
2. **断点补帧与快照对账**：客户端在内存与 `sessionStorage` 维护 `lastEventId` 与已见 `seenEventIds: Set<number>`；网络断开或刷新页面重连时：
   - 先请求 `GET /superagent/tasks/{task_id}` 获取最新权威快照（任务阶段、计划版本、全部 Worker 状态、待处理 Inbox、产物版本）；
   - 同时携带 `after_id = lastEventId` 建立 SSE 订阅；
   - 客户端按 `event_id` 严格去重，绝不重复追加消息、工具记录或重复弹窗审批卡。
3. **心跳保活**：服务端每 15 秒发送 `: heartbeat` SSE 注释帧防止反代断连；任务进入终态后推送终态事件并正常闭合，前端依据快照决定是否继续监听。
