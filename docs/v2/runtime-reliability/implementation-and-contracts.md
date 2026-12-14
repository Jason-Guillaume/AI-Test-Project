# 运行可靠性实现与共享契约说明（Implementation & Contracts）

[返回当前工程入口](../current.md) · [基线与发现](baseline-and-findings.md) · [迁移与回滚](migration-and-rollback.md)

## 1. 队列路由拓扑与物理并发契约（Track A — R03 / R09 / R10）

### 1.1 改造前后队列拓扑

| 维度 | 改造前 | 改造后 |
| --- | --- | --- |
| 队列划分 | 单一共享队列 `atp_execution` | 统一路由注册表 `backend/app/modules/execution/rq_routes.py`：`atp_agent`（规划/协作节点/评审）、`atp_pipeline`（普通执行与本地流水线）、`atp_background`（知识重建与维护），保留 `atp_execution` 兼容消费 |
| 物理消费者 | 单 RQ 容器且固定 `container_name` | 无固定名称、按车道独立扩缩容（`agent-worker`、`rq-worker` 兼消费 `atp_execution`、`background-worker`），支持单消费者回退 |
| 状态区分 | `Job.status="running"` 混同预留与执行 | 认领入队置 `phase="dispatched"`，Worker 实际执行推进为 `phase="running"`；`dispatch_capacity.lock_capacity`（PG 事务咨询锁 17424）原子核算全局/项目配额 |
| RQ 可用性判定 | 可空返回值混淆缺失与传输故障 | `QueueState` 四态枚举：`ACTIVE` / `TERMINAL` / `NOT_FOUND` / `UNKNOWN`；`probe_claim()` 归一化 naive/aware UTC，对 `UNKNOWN` 仅续租不重放非幂等任务；`review_recovery` 与 `durable_planning` 统一在锁外核对 RQ |
| 公平调度 | 固定前 200（协作）与前 50（普通任务） | 协作任务采用冻结 ceiling + Redis 游标锁 200/页循环扫描 + 页内按项目轮转；普通任务分批跳过满配额项目消除饿死；暴露 `collect_workspace_scheduling_metrics()` 与分队列指标 |

## 2. SuperAgent 会话连续性与事件历史契约（Track B — R04 / R05）

- **游标语义与帧分离**：持久活动事件带数据库自增 `id:` 且 `persisted=true`；瞬态 `session.message.delta`、`turn.snapshot`、`stream.heartbeat`、`stream.reconnect` 严格不推进持久游标。
- **无损回放与防活锁**：终态重连先冻结高水位 `high_water`，按 200/页全部排空至 `cursor >= high_water` 后才发送终态帧；实时通道优先检查并复位 `ObserverChannel.needs_replay`，避免高频 delta 淹没溢出回放信号；跨进程观察优先通过 Redis PubSub 唤醒并在不可用时退化为自适应退避 DB 轮询。
- **历史分页与双游标**：单页上限保持 500，内部使用 `limit + 1`（最高 501）精确计算 `has_more`/`next_cursor`；会话轮次投影按最新 100 轮倒序分页（`before_turn_id`/`next_turn_cursor`）；前端 `resolveNextEventsPageParam` 独立推进双游标，耗尽侧严格传 `undefined`；`stream.reconnect` 正常轮转无缝续接不消耗网络重试配额。
- **资源与鉴权边界**：发送流与重连流返回 `StreamingResponse` 前显式 `db.close()`；重连流每 15s 复核项目/用户授权；跨项目与跨用户访问返回 403/404。

## 3. 流水线脱敏、尝试日志与权威终态契约（Track C — R01 / R06 / R07 / R08）

- **流式脱敏（R01）**：`RunnerLogStream` 采用行级缓冲 + 重叠区间合并 + 超长行保守抑制（`_MAX_LINE=64KiB`）+ 日志上限截断元数据（`_MAX_LOG=64MiB`）；收紧 `_safe_progress` 杜绝无密钥列表时提前拆分敏感关键字前缀；进程退出后循环排空管道至 EOF 消除 >64KiB 尾日志丢失；`::set-output` 仅接受完整且未涉密的边界输出。
- **Attempt 级不可变历史（R06）**：新增 `pipeline_step_runs.attempts` JSONB（迁移 `pipeline_attempt_history`），每试次独立落盘 `project_<id>/log/run_<id>/<sha256(step_key)>/attempt_<n>_<nonce>.log`（`open("xb")` 独占新建 + `resolve().is_relative_to()` 路径 containment 校验）；中断回填 `duration_ms`/`size_bytes`/`sha256`/`log_artifact_id` 与 `retry_reason`；合并总日志改为 64KiB 分块流式写入（上限 16MiB）防 OOM。
- **实时 SSE 与大日志前端（R07）**：`read_log_page` 严格按完整 UTF-8 字符边界推进字节偏移；`stream_log_sse` 在线程池读取、每 3s 短事务复核鉴权、10s 心跳、支持 `event: log/done/reset/denied/reconnect`；前端 `LogViewer` 采用 10,000 行 / 2MB 有界增量缓冲与固定行高虚拟滚动；`JobLogDrawer` 正确处理 `reconnect`/`reset`/`AuthExpiredError`、对 >1.5MB 已完成日志从尾部窗口加载并深链 `?report=<id>`。
- **权威终态收口（R08）**：统一 `resolve_test_run_override_status`；`get_pipeline_run` 遇取消统一走 `reconcile_pipeline_run_with_terminal_job` 消除僵尸；`job.status="succeeded"` 但缺测试证据或存在未完成步骤时，`PipelineRun` 与 `TestRun` 一致收口为 `incomplete`；归档入口前置 `check_claim` 防过期 Worker 写入孤儿产物。

## 4. 生产部署安全与 API / Schema 契约（Track D & E — R02 / R11 / R13 / R14）

- **部署剖面**：保留 `docker-compose.v2.yml`（全回环绑定、可选服务 profile 默认关闭），独立提供 `deploy/compose.production.yml`、`deploy/env/{development,production}.env.example`、`deploy/scripts/{healthcheck,backup,rollback}.sh` 与 `deploy/check_production.py`；`frontend/nginx.conf` 补齐流水线日志 SSE 防缓冲配置；`config.py` 强制 fail-closed（拦截已知开发密钥、开发派生 Fernet 密钥、重复轮换密钥、非 ASCII 密钥与弱连接凭据）。
- **API 与类型同步**：`PipelineAttemptOut` 新增可选字段 `retry_reason: str | None = None`，`GET /projects/{project_id}/superagent/conversations/{session_id}/turns/{client_message_id}/events` 补齐 `before_id` 参数；已重新导出 `frontend/openapi.json` 并通过 `npm run gen:api` 同步 `frontend/src/api/schema.d.ts`（411 路径，门禁校验 100% 一致）。
- **包结构治理**：仅将 3 个零出度纯叶模块机械迁入 `agents/context/` 与 `agents/artifacts/`，所有 ORM 入口与 5 条 RQ 序列化路径保持兼容。
