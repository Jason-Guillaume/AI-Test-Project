# Knowledge Center V2 生产路径集成 — 缺陷处置矩阵（IC01–IC08）

> **基线实现 SHA**：`a3829f60c2925d4e8d226a43bda7304f7061a2a4`（远端证据 HEAD：`cced3820c12f7fa5fd77a4d520cc0e84f7ef7102`）  
> **最终不可变测试实现 SHA**：`ef240049d904aa6b63d87a5b09492fee3c469cd6`（含 Final Budget Safety Closure F01–F07）  
> **工作分支**：`feature/knowledge-center-production-integration`

## 1. IC01–IC08 总体处置矩阵

| 编号 | 级别 | 基线确认状态 | 实际生产路径修复 | 验收用例与结果 | 剩余外部/服务器门禁风险 |
|---|---|---|---|---|---|
| **IC01** | P0 | **已复现缺陷**：基线 `test_ic01` 显示 `max_calls=1` 下真实 Worker 发起 3 次模型调用（未传 `budget_ledger`） | 入队冻结 `budget_policy` 至 `Job.effective_config_json`；`model_binding.py` 生产 fail-closed 强校验 `budget_ledger` 与未知定价阻断；每次出站前短事务预留、后核销/保留 `uncertain_*`；重启/续跑从 `Job.usage_json` 水合；预算耗尽立即短路 | `test_ic01` + IT01–IT04 **PASS**（`max_calls=1` 严格拦截第 2 次调用） | 外部真实计费模型实测留待 IT28 / S04；网络发包后至本地确认前崩溃窗口无法保证外部 exactly-once 计费（已保守记为 uncertain） |
| **IC02** | P0 | **已复现缺陷**：基线 `test_ic02` 显示 25 篇文档 cap 20 时持久化 `coverage_total=20` 且误标 `ready` | `preview` / `enqueue` / `snapshot` / `worker` / `publication` 全链路贯通 `ScopePlan` 与 `source_manifest_json` v2（完整 `all_members` 与 `total_authorized`）；绑定 `expected_manifest_digest`（漂移返回 409）；复用子摘要绑定精确 `(summary_id, revision_number, ...)` 并在发布事务重验 | `test_ic02` + IT05–IT07 **PASS**（305 篇 cap 20 分母=305、首批 `partial`） | 无本地未决项 |
| **IC03** | P0 | **已确认缺失**：`all_members[:cap]` 恒定切片，无游标推进与续跑端点 | 新增 `POST /summary-jobs/{job_id}/continue` 与 `continuation.py`；稳定 `root_job_id` + `frozen_manifest_digest` + `document_id ASC` 游标；跨批复用前批摘要并按全量分母综合；同 `(root_job_id, after_document_id)` 幂等；成员漂移返回 409 并保护既有 `is_current=True`；`SummaryBackfillModal` 接入续跑按钮与 409 刷新 | IT08–IT10 **PASS**（45 篇 20→40→45 零重复调用；305 篇 16 批全遍历） | 期间 QA 抓出并根治了跨文档 `section_key` 检查点键碰撞 P0 Bug；真实多进程 RQ 队列调度留待 IT28 / S07 |
| **IC04** | P1 | **已复现缺陷**：基线 `test_ic04` 显示 `async_index=true` 上传并执行 `execute_knowledge_index_job` 后摘要任务数为 0 | `index_document_pipeline` 返回 `projection_revision`/`projection_changed`；投影同事务原子写入 `metadata_json["auto_summary_intent"]`；提交后在同步/异步索引/`reparse`/`retry_failed`/`business_sync` 统一幂等派发；调度失败不影响上传 201；`reconcile_pending_auto_summaries` 仅补偿 `pending/dispatch_failed` 绝不回填存量；Worker 执行前二次复核开关/模型/可见性 | `test_ic04` + IT11–IT13 **PASS** | 真实独立 RQ Worker 进程链路留待 IT28 / S03 |
| **IC05** | P1 | **已复现缺陷**：基线 `test_ic05` 显示 `worker.py` 仅接受 `ready` 章节而丢弃 `partial` 章节有效证据 | 删除 `worker.py` 重复文档编排循环，所有作用域统一委托 `engine.py`（共享预算账本、检查点、取消感知、心跳）；保留 `partial` 章节/文档有效证据；0 处理单元严禁 `ready`；跨层累计真实用量 | `test_ic05` + IT14–IT16 **PASS** | 无本地未决项 |
| **IC06** | P1 | **已确认风险/缺陷**：`worker.py` 未接分片级检查点且退出覆盖 `result_summary`；取消与发布锁序不一致 | 接入分片/章节/文档级 `Job.result_summary["checkpoints"]`（命名空间 `doc:{id}:sec:{id}:{key}` / `part:{sha}`）且退出合并绝不覆盖；`retry_summary_job` 继承匹配签名检查点；统一全局确定性锁序 `Job FOR UPDATE → scope advisory lock (升序) → KnowledgeSummary FOR UPDATE (id 升序)`；过期 Worker 遇 `fenced` 立即中止且禁写任何状态 | IT17–IT20 **PASS**（双 PG Session + `threading.Barrier` 竞态验证） | 真实跨进程 `SIGKILL` RQ Worker 硬杀恢复留待 IT28 / S05 |
| **IC07** | P1 | **已复现缺陷**：基线 `test_ic07` 显示 `task_knowledge_with_diagnostics` 与 `handle_search_knowledge` 均返回 `summary_routing_trace=None` | `RetrievalConfig` 增默认关闭的 `use_summary_routing` / `summary_trust_policy`；全量 SuperAgent 入口（Conversation/Task Supervisor、Planner、Worker、工具 `search_knowledge`）按优先级解析策略并透传有界 `summary_routing_trace` 至 `rag.retrieval.completed` / `tool.completed` / `TraceRecorder`；原始分片始终为唯一权威证据；`PageContext.handoffDraft` + `context_resolver.py` 闭环权限（viewer 403）、防篡改 excerpt（422）与版本漂移校验 | `test_ic07` + IT21–IT23 **PASS** | 真实外部模型与 SSE 反向代理重连留待 IT28 / S08 & S10 |
| **IC08** | P1 | **已确认缺口**：历史文档含过期 `1a65efe` 引用与过时 push 描述；缺少真实生产路径集成测试 | 新增 5 个生产路径集成测试文件（24 项真实 DB/API/Worker/并发/Agent 用例）；运行 Chromium Playwright E2E（IT24–IT25）与 305 文档性能基准；在不可变实现 SHA `20029b3` 上运行全新 11/11 全量质量门禁；对历史 V2 文档补充事实勘误说明 | IT01–IT27 **LOCAL PASS** | Firefox/WebKit 跨浏览器与授权 Staging 验收（IT28 / S01–S11）标为 `NOT RUN` |

## 2. 本次集成中发现并修复的额外生产缺陷
- **跨文档检查点键碰撞（P0，由 Agent C 在 IT08/IT09 独立发现）**：多文档聚合时 `engine.py` 原以 `section:<section_key>` 作为共享检查点键，导致同批第 2–20 篇文档误命中第 1 篇文档检查点并跳过模型调用。已修复为 `doc:{doc_id}:sec:{sec_id}:{section_key}` 并在 `worker.py` 按文档命名空间过滤，复测 45 篇与 305 篇每篇文档均精确调用 1 次。
- **默认输出 Token 预算阈值冲突**：`SummaryConfig.max_output_tokens` 默认 1500 而 `call_summary_llm` 默认请求 `max_tokens=1600`，已在 `model_binding.py` 中按 `budget_ledger.policy.max_output_tokens` 封顶出站 `max_tokens`。
- **既有 Agent 测试 `SimpleNamespace` 兼容**：`task_context.py` 与 `toolset_builder.py` 读取新增字段改为 `getattr` 安全访问，保持既有单测 100% 兼容。

## 3. Final Budget Safety Closure（F01–F08，基于 `550fe25` → `ef24004`）

| 编号 | 问题描述 | 实施修复 | 独立 QA 回归证据（`test_budget_safety_closure.py`） | 状态 |
|---|---|---|---|---|
| **F01** | 崩溃前未结清的在途预留（`active_reservations`）在重启水合时被丢弃 | `budget.py` 快照保留 `active_reservations` 与有界 `recovered_reservation_ids`；`from_snapshot()` 一次性保守折算为 `uncertain_calls`/`uncertain_tokens` 并由 `worker.py` Phase 1 立即回写 DB，跨多次恢复绝不重复计数 | `test_f01_crash_before_reconciliation_recovers_without_double_counting` | **PASS** |
| **F02** | 跨批次续跑与重试未统一强制根任务累计预算 | `checkpoints.py` 按 `Job.id ASC` 锁 `[root_job, current_job]` 双写 `usage_json`；`jobs.py`/`continuation.py`/`worker.py` 跨续跑与重试强制保留 `root_job_id`、冻结 `budget_policy` 与根任务累计消耗 | `test_f02_cumulative_root_budget_across_continuations_and_retries` | **PASS** |
| **F03** | 预算预留持久化失败/失锁/取消未严格阻断出站 | 新增 `SummaryBudgetPersistenceError`；`persist_job_budget_snapshot` 校验取消/租约/DB 失败严格抛异常；`reserve()` 在 `_emit_state()` 失败时回滚内存预留并抛错阻断模型出站（0 调用） | `test_f03_reservation_persistence_strictly_fail_closed` | **PASS** |
| **F04** | Provider 请求超时未受剩余墙钟预算封顶 | `model_binding.py` 新增 `_bound_attempt_timeout()`，每次 HTTP/Adapter 出站前以 `min(eff_timeout, remaining_wall_clock_seconds)` 封顶超时，剩余 <= 0 直接阻断 | `test_f04_provider_timeout_bounded_by_remaining_wall_clock` | **PASS** |
| **F05** | 续跑未校验父任务终态及并发未终结兄弟任务 | `continuation.py` 锁根/父任务后校验 `parent.status == "succeeded"`（409 `PARENT_JOB_NOT_FINISHED`/`PARENT_JOB_NOT_CONTINUABLE`）、无活跃并发子任务（409 `CONTINUATION_IN_PROGRESS`）、游标顺序与根任务累计预算（409 `BUDGET_EXHAUSTED`） | `test_f05_continuation_eligibility_and_parent_ordering` | **PASS** |
| **F06** | `reconcile_pending_auto_summaries` 缺少真实调度入口 | `auto_scheduler.py` 新增 `reconcile_all_pending_auto_summaries()` 并于 `app/workers/scheduler_entry.py` 注册周期任务 `atp_reconcile_pending_auto_summaries`（60s，单实例合并） | `test_f06_auto_summary_reconcile_scheduler_entrypoint` | **PASS** |
| **F07** | 自动续跑派发失败静默吞错且伪造 `is_admin=True` | `maybe_enqueue_auto_continuation` 改为 `is_admin=False` + `internal_continuation=True` 并返回 `(next_job_id, dispatch_error)`；失败时写入 `auto_continue_dispatch_failed=True` / `auto_continue_error` / `continuation_available=True` 可观测且可手动 `/continue` 恢复 | `test_f07_failed_auto_continuation_dispatch_observable_and_recoverable` | **PASS** |
| **F08** | 发布文档中远端推送状态与测试 SHA 过时 | 更新 `release-decision.md`、`findings-disposition.md`、`test-results.md`、`server-acceptance.md`、`agent-task-ledger.md` 对齐最终测试 SHA `ef24004` 与已推送远端状态 | 文档核对 + 纯证据提交校验 | **PASS** |
