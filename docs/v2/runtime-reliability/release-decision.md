# 发布判定与验收签核（Release Decision）

[返回当前工程入口](../current.md) · [基线与发现](baseline-and-findings.md) · [测试结果](test-results.md) · [服务器验收手册](server-acceptance.md)

## 1. 最终发布结论

> **判定状态：`LOCAL READY / SERVER ACCEPTANCE PENDING`**

- **判定依据**：在集成冻结提交 `921535243cfb00ce1021246cee2ec3cfebe14783` 上，全部 **11 项强制本地工程质量门禁全部通过**（含全仓后端 pytest **295 passed / 0 failed**、前端 TypeScript/ESLint/18 项单测/生产构建、OpenAPI/TS 契约一致、Alembic 单头升降级、生产部署契约与受控性能基准），且范围内无未解决的高危/阻断缺陷。
- **未满足直接上线条件的原因**：真实 LLM 供应商与预算验证、授权外部 MCP、完整隔离栈 Playwright 浏览器回归（Chromium/Firefox/WebKit）、2,000 用例目标主机容量压测、宿主机 TLS/防火墙与 `pg_restore` 实库恢复演练均依赖获授权的目标验收环境，尚待操作员按 [server-acceptance.md](server-acceptance.md) 执行签核。**本判定不构成生产上线批准。**

## 2. R01–R14 处置矩阵

| ID | 优先级 | 处置状态 | 关键变更与证据 |
| --- | --- | --- | --- |
| R01 | P0 | 已修复并验证 | `runner_utils.py`/`runner.py` 行级重叠脱敏、收紧 `_safe_progress`、退出循环排空尾日志；20 MiB 压测零泄漏、`test_pipeline_attempt_logs.py` & `test_pipeline_heartbeat_and_recovery.py` PASS |
| R02 | P0 | 已修复并验证（实网待验收） | `config.py` fail-closed（拦截开发密钥/派生密钥/重复轮换密钥）、`frontend/nginx.conf` 流水线 SSE 防缓冲、`deploy/compose.production.yml` 内网隔离与资源/探针、`deploy/env/*.env.example`、`deploy/scripts/*.sh`、`deploy/check_production.py` & `test_production_readiness.py` PASS |
| R03 | P0 | 已修复并验证 | `rq_routes.py` 分车道路由（`atp_agent`/`atp_pipeline`/`atp_background` + 兼容 `atp_execution`）、无固定名多物理消费者、`dispatched`/`running` 状态分离；`test_consumer_isolation.py` 与基准脚本实测双 Agent 物理重叠 `0.6002s` |
| R04 | P1 | 已修复并验证 | `conversation_turn_reconnect.py`/`conversation_router.py` 冻结高水位无损回放、消除 `needs_replay` 活锁、Redis PubSub + 自适应退避降级、`stream.reconnect` 无缝轮转、返回前 `db.close()`；`test_conversation_replay.py` PASS |
| R05 | P1 | 已修复并验证 | `conversation_event_history.py` `limit+1`（上限 501）与 `before_id`/`before_turn_id` 倒序分页、前端双游标独立推进（不伪造 `1`）；`test_conversation_replay.py` & `sseActivityReducer.test.mjs` PASS |
| R06 | P1 | 已修复并验证 | `pipeline_attempt_history` 迁移、`PipelineStepRun.attempts`、`attempt_{n}_{nonce}.log` 独占写入与路径 containment 校验、中断元数据回填与流式合并总日志；`test_pipeline_attempt_logs.py` PASS |
| R07 | P1 | 已修复并验证 | `read_log_page` UTF-8 字符边界安全、`stream_log_sse` 心跳/轮转/复核、`LogViewer` 10,000 行 / 2MB 有界虚拟滚动、`JobLogDrawer` `reconnect`/`reset`/尾部窗口/深链 `?report=`；`test_pipeline_log_delivery.py` & `logViewer.test.mjs` PASS |
| R08 | P1 | 已修复并验证 | `schedule_dispatcher.py`/`pipeline_run_service.py`/`result_archiver.py` 统一终态映射、取消统一收口消除僵尸、缺证据一致收口 `incomplete`、归档前置 `check_claim`；`test_pipeline_log_delivery.py` PASS |
| R09 | P1 | 已修复并验证 | `QueueState` 四态、`probe_claim` 时区归一化、非幂等任务 `UNKNOWN` 仅续租、`durable_planning` 与 `review_recovery` 锁外核对 RQ、单条入队故障隔离；`test_queue_reconciliation.py` PASS |
| R10 | P1 | 已修复并验证 | 协作任务 Redis 游标锁 + 200/页循环扫描 + 项目轮转、`claim_pending_jobs` 分批跳过满配额项目、`collect_workspace_scheduling_metrics`；`test_fair_scheduling.py` PASS |
| R11 | P2 | 已按范围治理并验证 | Wave 3 独立提交 `9215352` 将 3 个纯叶模块迁至 `agents/context/` 与 `agents/artifacts/`，ORM 与 5 条 RQ 序列化路径 100% 兼容 |
| R12 | P2 | 已修复并验证 | `scripts/quality_gate.py` 覆盖 11 项全量本地门禁（含 `npm run build` 与 `deploy/check_production.py`），新增 `scripts/benchmark_runtime_reliability.py` |
| R13 | P2 | 已评估并兼容保留 | `test_plans` / `test_plan_items` 归类兼容保留、无删表，维护 `scripts/export_legacy_test_plans.py` 只读快照方案 |
| R14 | P2 | 已收敛并验证 | 建立 `docs/v2/current.md` 与 `docs/v2/history.md` 及 `docs/v2/runtime-reliability/` 完整交付件，0 死链 |

## 3. AC-01–AC-18 跨领域验收签核

| ID | 验收场景 | 本地状态 | 说明 / 外部验收边界 |
| --- | --- | --- | --- |
| AC-01 | 双独立 Agent 节点 + 长阻塞流水线 | `PASS` | 真实多进程 RQ 实测重叠 `0.6002s`（PID 11931/11932 vs 11923） |
| AC-02 | DAG 依赖与人工审批门禁 | `PASS` | `test_consumer_isolation.py` + SuperAgent 审批/DAG 回归套件 PASS |
| AC-03 | Redis 短时不可用与恢复 | `PASS` | `test_queue_reconciliation.py` 保留租约、不伪造死亡、非幂等不重放 |
| AC-04 | Worker 物理终止与围栏防晚写 | `PASS` | `os._exit(17)` + 过期 claim 拒绝写入与并发恢复测试 PASS |
| AC-05 | >200 活跃任务跨项目公平调度 | `PASS` | `test_fair_scheduling.py` 205 阻塞任务 + 双调度器无重派 + 跳过 60 满配额任务 PASS |
| AC-06 | 1,200 持久事件与 >100 轮分页 | `PASS` | 后端 1,200 翻页 + 基准 `32.77ms` + 前端 18/18 单测 PASS（浏览器实跑待预发栈） |
| AC-07 | 多进程流重连与最终回复一致性 | `PASS` | `test_conversation_replay.py` 双观察者/高频 delta/`needs_replay`/轮转 PASS |
| AC-08 | 合成密钥流式脱敏与 UTF-8 跨页 | `PASS` | 逐字符切分、20 MiB 零泄漏、UTF-8 跨页字节一致 PASS |
| AC-09 | 流水线先失败后重试双 attempt 留存 | `PASS` | `test_pipeline_attempt_logs.py` 不可变日志、中断元数据与重试原因 PASS |
| AC-10 | 高吞吐日志、静默心跳、取消与超时 | `PASS` | `test_pipeline_heartbeat_and_recovery.py` & `test_pipeline_log_delivery.py` PASS |
| AC-11 | 大日志与前端有界缓存/虚拟滚动 | `PASS` | 20 MiB 吞吐 `26.23 MiB/s`、分页 `0.027s`、`LogViewer` 2MB/10,000 行单测 PASS（浏览器堆实测待预发栈） |
| AC-12 | 全终态组合与并发收口幂等性 | `PASS` | `test_pipeline_log_delivery.py` 覆盖缺证据/有证据/缺 Job/取消/过期写入 |
| AC-13 | 生产配置误配拦截与内网隔离 | `PASS` | `deploy/check_production.py` + `test_production_readiness.py` PASS（宿主 TLS/防火墙待服务器验收） |
| AC-14 | 空库初始化与单头升降级 | `PASS` | Alembic `pipeline_attempt_history` 单头升级/降级/再升级全通过 |
| AC-15 | 跨项目/跨用户权限边界 | `PASS` | 新增日志/SSE/下载与会话历史/重连流跨租户 403/404 回归 PASS |
| AC-16 | 既有业务全流程回归 | `PASS` | 后端全仓 **295/295 PASS** 覆盖需求/用例/执行/报告/缺陷/接口/Web/知识库/回收站/流水线 |
| AC-17 | 仓库治理与契约同步 | `PASS` | Wave 3 独立重构提交 `9215352`，0 循环依赖，5 条 RQ 路径与 OpenAPI 同步 |
| AC-18 | 同 SHA 全量发布门禁 | `PASS` | `9215352` 11/11 门禁全绿，无未解决高危缺陷 |

## 4. 下一步授权动作

1. 由仓库负责人评审 `codex/runtime-reliability` 分支提交并决定是否合入 `develop` / 发布候选分支（不直推 `main`）。
2. 由获授权操作员在独立预发/验收环境按 [server-acceptance.md](server-acceptance.md) 与 [migration-and-rollback.md](migration-and-rollback.md) 执行：镜像构建与配置校验 → 数据库备份与空库 `pg_restore` 演练 → 隔离部署与真实供应商/MCP/Chromium+Firefox+WebKit 浏览器及 2,000 用例容量验收 → 签署 `SERVER VERIFIED / RELEASE CANDIDATE`。
