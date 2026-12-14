# Knowledge Center V2 生产路径集成 — 缺陷处置矩阵（IC01–IC08）

> **基线实现 SHA**：`a3829f60c2925d4e8d226a43bda7304f7061a2a4`（远端证据 HEAD：`cced3820c12f7fa5fd77a4d520cc0e84f7ef7102`）  
> **最终不可变测试实现 SHA**：`20029b3fb5e52cfad73bd202ef2fb089b6bd7212`  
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
