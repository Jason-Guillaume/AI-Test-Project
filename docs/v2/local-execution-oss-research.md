# AI-Test-Project 原生任务调度与本地流水线开源技术调研及选型报告

## 1. 调研范围与实际审查仓库

本次调研实际克隆并审查了以下候选开源项目源码（非仅阅读 README）：

| 候选项目 | 仓库与审查 Commit | 许可证 | Python / 运行时要求 | 源码归类 | 选型结论 |
| --- | --- | --- | --- | --- | --- |
| **DBOS Transact** | `dbos-inc/dbos-transact-py` (`b7100a14`, v3.7.0) | MIT | Python `>=3.10`（实测 3.14.5 通过） | 候选对比（未选用） | 淘汰：侵入性强、自建 14 张 `dbos` 系统表与 20 连接池，与平台唯一 `jobs` 状态机双轨冲突 |
| **RQ (Redis Queue)** | `rq/rq` (`28813260`, v3.0.1) | BSD-2-Clause | Python `>=3.10`（实测 3.14.5 通过） | `SDK_INTEGRATION` | **主任务调度队列选型**：轻量、复用平台已有 Redis，与平台唯一 PostgreSQL `jobs` 状态机解耦协作 |
| **Task (`go-task`)** | `go-task/task` (`60408402`, v3) | MIT | Go 1.26.8（单二进制 CLI） | 参考语法/兼容格式 | 作为可选声明式 YAML (`Taskfile.yml`) 解析格式兼容，不强绑定平台 |
| **doit** | `pydoit/doit` (`645510f8`, 0.38.0.dev0) | MIT | Python `>=3.11`（零外部依赖） | 参考 DAG 依赖语义 | 参考其 `TaskControl` 依赖与拓扑环路检测语义，自研轻量 DAG 编排器以支持数据库持久化与失败步骤重跑 |
| **APScheduler** | `agronholm/apscheduler` (`a37e6c97`, 4.x/3.x) | MIT | Python `>=3.11` | `SDK_INTEGRATION` | **按需定时调度选型**：用于流水线 Cron 触发管理 |
| **Allure 2** | `allure-framework/allure2` (`f61495a4`, CLI 2.46.2) | Apache-2.0 | JVM 17+ / Node CLI wrapper | `SERVICE_INTEGRATION` | **真实测试报告选型**：真实调用 `allure generate` 生成静态报告 |
| **Git CLI** | 本地 `/usr/bin/git` | GPL-2.0（独立 CLI 进程调用，非源码链接） | 系统内置 CLI | `SERVICE_INTEGRATION` | **工作区管理选型**：受控参数列表子进程调用，无 shell 注入 |

---

## 2. DBOS Transact vs RQ 真实 PoC 实测对比

测试环境：macOS，Python 3.14.5，PostgreSQL 16 (`atp-v2-postgres`, 端口 5433)，Redis 7 (`atp-v2-redis`, 端口 6380)。

### 2.1 DBOS Transact (`v3.7.0`) 实测结果
- 执行脚本：`poc_dbos.py`（验证幂等 workflow_id 去重、并发为 2 的队列入队与执行、系统表统计）
- 实测输出：
  ```text
  DBOS_POC_OK elapsed=5.56s peak_mem_mb=28.83 dbos_tables=14
  ['application_versions', 'dbos_migrations', 'event_dispatch_kv', 'external_objects',
   'notifications', 'operation_outputs', 'queues', 'streams', 'workflow_events',
   'workflow_events_history', 'workflow_input', 'workflow_output', 'workflow_schedules',
   'workflow_status']
  ```
- 源码审查发现的架构风险（`dbos/_recovery.py`、`dbos/_queue.py`、`dbos/_sys_db.py`）：
  1. 首次启动自动运行 136 步内置迁移，额外创建 `dbos` schema 下 **14 张系统表**与独立 `pool_size=20` 连接池，严重冲击平台表数量治理规范。
  2. API 变更频繁（v3.7.0 禁止直接构造 `Queue`，必须在 `DBOS.launch()` 后调用 `DBOS.register_queue`），且强绑定全局单例。
  3. 取消机制仅在步骤边界抛 `DBOSWorkflowCancelledError`，无法直接终止正在运行的外部测试子进程树。
  4. 任务状态存在于 `dbos.workflow_status`，与平台唯一 `jobs` 表形成两套状态源。

### 2.2 RQ (`v3.0.1`) 实测结果
- 执行脚本：`poc_rq.py` + `poc_rq_tasks.py`（验证任务入队、任务依赖 `depends_on`、重试 `Retry(max=2)`、取消 `job.cancel()` 与 Worker 执行）
- 实测输出：
  ```text
  RQ_POC_OK elapsed=0.16s peak_mem_mb=0.73 statuses=(JobStatus.FINISHED,JobStatus.FINISHED,JobStatus.CANCELED)
  ```
- 源码审查发现（`rq/command.py`、`rq/timeouts.py`、`rq/worker/`）：
  1. 轻量极简，内存占用仅 **0.73 MB**（DBOS 的 1/39），启动耗时 **0.16s**，零额外数据库表。
  2. 直接复用平台已有 Redis，通过 `rq/command.py` PubSub 指令机制支持向运行中 Worker 发送停止命令。
  3. 局限性：RQ 自身仅存 Redis 态，不支持复杂项目级配额、人工审批暂停（`waiting_approval`）与复杂崩溃后幂等策略区分。

---

## 3. 最终主任务调度体系架构决策

**最终仅选用一套主任务调度体系**：
- **唯一权威状态机与持久化**：PostgreSQL 平台统一 `jobs` / `job_events` / `project_execution_quotas` 表，承载全部 7 个统一状态（`queued`、`running`、`waiting_approval`、`succeeded`、`failed`、`cancelled`、`timed_out`）、优先级、项目级并发配额、依赖关系、租约心跳与人工审批。
- **异步队列与执行解耦**：集成 **RQ (`rq`)** 作为分布式/多进程异步队列分发后端，并提供同语义的内置受控后台 Worker 池（当单机无独立 RQ worker 进程或测试模式下自动兜底，保证 FastAPI 请求线程绝不阻塞）。
- **崩溃恢复与安全重试**：通过租约（`lease_expires_at` + 周期心跳 `heartbeat_at`）检测失联任务；重启或巡检时，仅对 `is_idempotent=True` 且未超 `max_retries` 的任务重新入队，非幂等任务严禁盲目重试，直接置为 `failed` 并记录事件。
- **进程树终止**：本地 Runner 以 `start_new_session=True` 启动独立进程组，取消或超时时通过 `os.killpg` 真实终止整个子进程树。
