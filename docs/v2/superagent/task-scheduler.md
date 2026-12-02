# 统一任务调度、并发控制与重启恢复契约

## 本轮整改

独立调度入口定时查找就绪节点，将持久化的 Job 试次投递至现有 RQ 队列。租约和数据库 advisory lock 防止同一试次重复执行，现有进程内调度仅供隔离测试。

## 1. 复用唯一作业底座（`Job` / `JobEvent`）

所有后台任务（SuperAgent 父任务、Worker 子任务、测试运行、本地流水线、知识库索引）均持久化为 `jobs` 与 `job_events`，前端「我的任务」与「执行记录」分别按 `job_type` 视图解析同一权威表：
- 新增 `jobs` 关系列：`parent_job_id`、`root_job_id`、`phase`、`status_reason`、`pause_requested`、`role_name`、`attempt_no`、`effective_config_json`、`usage_json`。
- **父任务不占 Worker 槽位**：`job_type='superagent_parent'` 仅作为协调者推进 DAG 调度与汇总状态，不计入 `max_concurrency` 并发执行槽位；仅实际运行中的 `superagent_worker` 子任务占用槽位。

## 2. 状态机与细粒度 `phase` 映射

保留既有 `Job.status` 枚举向后兼容（`queued | running | waiting_approval | succeeded | failed | cancelled | timed_out`），通过 `Job.phase` + `Job.status_reason` 精确表达全生命周期 14 态：

| `phase` | 对应 `Job.status` | 含义与允许操作 |
| --- | --- | --- |
| `planning` | `running` | Planner 正在生成/校验计划 |
| `ready` | `queued` | 前置依赖全部完成，等待并发槽位 |
| `queued` | `queued` | 已入队，等待前置依赖或调度 |
| `running` | `running` | Worker 正在真实执行（持有心跳租约） |
| `waiting_input` | `waiting_approval` | 等待人工确认计划或补充缺失业务规则（仅阻断本节点与下游） |
| `waiting_approval` | `waiting_approval` | 等待高风险操作审批（仅阻断本节点与下游） |
| `pause_requested` | `running` | 前端已发出暂停请求，等待后端到达安全检查点确认（诚实展示“暂停请求中”） |
| `paused` | `waiting_approval` | 已在安全检查点停驻，可恢复（`resume`）或取消（`cancel`） |
| `resuming` | `running` | 正在恢复上下文与重新入队 |
| `completed` | `succeeded` | 全部必选节点完成（区别于“产物是否已人工审核入库”） |
| `partially_failed` | `failed` | 部分分支失败，已完成分支产物已保留，可只重试失败 Worker |
| `failed` | `failed` | 执行失败，记录真实错误原因，可按幂等策略重试 |
| `cancelled` | `cancelled` | 用户或级联取消，保留已完成产物 |
| `timed_out` | `timed_out` | 超出超时上限，记录真实超时点与恢复路径 |

## 3. DAG 并发调度与预算限额

1. **就绪判定**：当节点状态为 `queued`，且其 `depends_on_keys` 中全部前驱节点 `phase == 'completed'` 时转为 `ready`；在任务并发上限（默认 `3`）、项目 `ProjectExecutionQuota.max_concurrent_jobs`、组织/供应商限流与优先级约束下，**同一波次独立就绪节点真实并发执行**（以重叠的 `started_at` / `finished_at` 时间戳为证）。
2. **局部失败与隔离重试**：
   - 某 Worker 失败仅将**依赖它的下游节点**标为 `blocked_by_dependency`，无关并行分支继续运行；
   - 重试仅对受影响 Worker 创建新 `attempt_no + 1` 并保留所有成功节点的输出；
   - 所有副作用写操作绑定 `idempotency_key`（如 `task:{tid}:worker:{wid}:op:{hash}`），严禁重试导致重复副作用。
3. **安全检查点暂停**：
   - 调用 `pause` 时先持久化 `pause_requested=True, phase='pause_requested'`；
   - 不可中断的外部请求进行中绝不谎报 `paused`，待模型步边界或工具调用边界检查 `pause_requested` 后安全转入 `paused` 并发出确认事件。
4. **预算强制熔断**：每次派发前与每次模型/工具步返回后校验项目/任务 `token_budget`、`cost_budget_usd`、`timeout_seconds`、`max_nodes`，超限立即中止派发并记录 `BUDGET_EXCEEDED`。

## 4. 跨请求与服务重启耐久恢复

- 所有任务状态、计划版本、Worker 尝试、待处理请求、草稿产物与事件均持久化在 PostgreSQL；进程重启后通过 `recover_stale_jobs(db, project_id=...)`（**严格按项目隔离修复原越权缺陷**）扫描租约过期任务：
  - 幂等只读/草稿生成 Worker：安全重置为 `ready` 重新派发（`attempt_no + 1`）并保留已完成兄弟节点；
  - 不可安全重放的外部副作用 Worker：明确转入 `failed (status_reason='INTERRUPTED_NON_IDEMPOTENT_REQUIRES_MANUAL_RETRY')`，提供可追溯日志与人工核查后安全重试路径。
