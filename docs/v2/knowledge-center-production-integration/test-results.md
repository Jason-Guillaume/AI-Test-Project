# Knowledge Center V2 生产路径集成 — 测试结果与验收矩阵（IT01–IT28）

> **权威测试实现 SHA**：`ef240049d904aa6b63d87a5b09492fee3c469cd6`（包含 Final Budget Safety Closure F01–F07）  
> **测试环境**：macOS（Python 3.14.5 / pytest 9.1.1 / Node / Playwright 1.64.0 Chromium / Docker PostgreSQL 16 `atp-v2-postgres` + Redis 7 `atp-v2-redis`）  
> **外部付费模型调用次数**：`0`（全部使用确定性计数适配器，零未授权真实 Provider 调用）

## 1. 同 SHA 全量质量门禁（IT26 / IT27）

- **测试 SHA**：`ef240049d904aa6b63d87a5b09492fee3c469cd6`
- **执行命令**：`caffeinate -i python3 scripts/quality_gate.py`
- **完成时间**：`2026-12-15 09:35:19 +08:00`（总耗时 `21m26s`）
- **退出码**：`0`
- **11/11 检查结果**：
  1. `[PASS]` Ruff 静态检查与圈复杂度（C901 <= 15）：`All checks passed!`
  2. `[PASS]` Import Linter 架构边界：`Contracts: 3 kept, 0 broken.`
  3. `[PASS]` 前后端循环依赖检查：`后端模块 15 个，前端节点 257 个，零循环依赖`
  4. `[PASS]` 命名、物理行数、函数长度（<=80）、Alembic 版本号与豁免表校验：全部通过
  5. `[PASS]` 全仓库 Python 语法与失效导入检查：全部通过
  6. `[PASS]` 禁止依赖（无 langgraph/jiwer/funasr/外部 CI）与开源许可证台账：全部通过
  7. `[PASS]` 前后端 OpenAPI 契约一致性：实时 OpenAPI、`frontend/openapi.json`、`frontend/src/api/schema.d.ts` 一致
  8. `[PASS]` 前端 TypeScript (`tsc -b`)、ESLint (`--max-warnings=0`)、单元测试 (`18/18 PASS`) 与生产构建 (`vite build`)：全部通过
  9. `[PASS]` 生产部署契约与配置边界校验 (`deploy/check_production.py`)：全部通过
  10. `[PASS]` Alembic 单一 head、空库初始化与 upgrade/downgrade/re-upgrade：全部通过（103 张表不变）
  11. `[PASS]` 后端 pytest 全量回归：**`374 passed, 0 failed, 17 warnings in 1211.72s`**（含 7 项 F01–F07 预算安全收口回归用例 + 5 项基线缺陷转绿用例 + 19 项 IT01–IT23 生产路径集成用例 + 全部历史 343 项用例）

## 2. 基线缺陷硬复现（红测 → 绿测对照）

- **基线 SHA**：`cced3820c12f7fa5fd77a4d520cc0e84f7ef7102`（零生产代码修改）
- **文件**：`backend/tests/knowledge/test_production_integration_baseline.py`
- **基线结果**：**`0 passed, 5 failed`**（全部命中真实业务断点：IC01 `3 <= 1`、IC02 `20 == 25`、IC04 `0 >= 1`、IC05 `1 in {2}`、IC07 `diag_trace=None`）
- **修复后结果（同 SHA `20029b3`）**：**`5 passed, 0 failed`**（零断言放宽）

## 3. 真实浏览器端到端验收（IT24–IT25）

- **命令**：在临时隔离后端（`uvicorn` + PostgreSQL 16 `testplatform_v2_kc_int`）与前端（`vite`）上执行 `npx playwright test e2e/knowledge-center.spec.ts --reporter=list`
- **浏览器**：Chromium（Playwright 1.64.0）
- **结果**：**`1 passed (17.5s)`**，零页面异常、零控制台错误；Firefox / WebKit 跨浏览器矩阵记为 `NOT RUN`（归入 IT28 / S10）。

## 4. IT01–IT28 逐项验收矩阵

| ID | 对应需求 | 验收证据位置 | 状态 | 说明 |
|---|---|---|---|---|
| **IT01** | IC01 真实预算拦截 | `test_integration_budget_scope.py::test_budget_cap_http_enqueue_to_worker_and_job_status` + `test_ic01` | **PASS** | HTTP 提交→真实 Worker→计数适配器，`max_calls=1` 拦截第 2 次调用，DB 用量一致 |
| **IT02** | IC01 全作用域共享账本 | `test_integration_budget_scope.py::test_shared_budget_ledger_across_scopes_and_fail_closed` | **PASS** | section/document/topic/base 与重试共享账本；缺失 ledger 生产 fail-closed |
| **IT03** | IC01 持久化预算与未知定价 | `test_integration_budget_scope.py::test_budget_hydrates_on_restart_uncertain_usage_and_unknown_pricing` | **PASS** | 重启水合 `Job.usage_json` 不重置；超时保守记 uncertain；未知定价+硬金额上限阻断 |
| **IT04** | IC01 长度/永久错误/墙钟 | `test_integration_budget_scope.py::test_oversized_input_permanent_error_no_retry_and_wall_clock_cap` | **PASS** | 超长上下文发包前拦截；401/400 永久错误不重试；墙钟耗尽止损 |
| **IT05** | IC02 305 文档全量持久化 | `test_integration_budget_scope.py::test_large_corpus_batch_cap_retains_full_manifest_and_partial_status` + `test_ic02` | **PASS** | 305 篇 cap 20 持久化全量 305 成员，`coverage_total=305`，首批 `partial` |
| **IT06** | IC02 预览与提交一致性 | `test_integration_budget_scope.py::test_preview_then_drift_returns_conflict_on_expected_manifest_digest` | **PASS** | 成员漂移后携带 `expected_manifest_digest` 返回 409 与刷新摘要 |
| **IT07** | IC02 子摘要精确复用校验 | `test_integration_budget_scope.py::test_child_summary_reuse_bound_to_exact_revision_and_blocks_rejected_stale` | **PASS** | 精确绑定 `(summary_id, revision_number, ...)`，驳回/删除/重建子摘要禁止复用 |
| **IT08** | IC03 真实多批续跑 | `test_integration_continuation_lifecycle.py::test_continuation_traverses_full_scope_without_duplicate_doc_calls` | **PASS** | 45 篇 20→40→45 零重复文档调用；305 篇 16 批全遍历每篇恰好 1 次 |
| **IT09** | IC03 恢复与幂等去重 | `test_integration_continuation_lifecycle.py::test_continuation_restart_and_duplicate_continue_is_idempotent` | **PASS** | 重复 `/continue` 幂等返回同一 job；累计预算与 `root_job_id` 保持一致 |
| **IT10** | IC03 漂移与取消保护 | `test_integration_continuation_lifecycle.py::test_continuation_membership_drift_and_cancel_fences_prior_current` | **PASS** | 批间成员变化/取消阻断旧链宣称全量当前态，保留既有有效摘要 |
| **IT11** | IC04 真实异步上传触发 | `test_integration_continuation_lifecycle.py::test_async_upload_http_defers_summary_until_index_worker_commits` + `test_ic04` | **PASS** | `async_index=true` 提交前 0 任务，索引 Worker 提交后恰好 1 个摘要任务 |
| **IT12** | IC04 事件矩阵零越权调用 | `test_integration_continuation_lifecycle.py::test_auto_summary_event_matrix_zero_unauthorized_calls` | **PASS** | auto-off/解析失败/纯 reindex/禁模型/延迟前删除或关开关/切配置不回填均 0 调用 |
| **IT13** | IC04 崩溃补偿与容错隔离 | `test_integration_continuation_lifecycle.py::test_reconcile_pending_auto_summaries_recovers_crash_without_backfill` | **PASS** | 补偿 `pending/dispatch_failed` 精确恢复 1 任务且不回填历史；调度失败不致上传失败 |
| **IT14** | IC05 长文档 Worker 等价性 | `test_integration_engine_concurrency_agent.py::test_large_section_worker_matches_direct_engine_tail_sentinel_and_bounds` | **PASS** | 65k+ 章节与超长单块尾部哨兵、覆盖度与有界输入与直接引擎等价 |
| **IT15** | IC05 部分失败证据保留 | `test_integration_engine_concurrency_agent.py::test_partition_failure_retains_valid_evidence_and_zero_processed_never_ready` + `test_ic05` | **PASS** | 单分片失败保留成功分区证据与 `partial`；0 处理绝不为 `ready` |
| **IT16** | IC05 禁兜底与中途取消 | `test_integration_engine_concurrency_agent.py::test_strict_no_fallback_and_mid_partition_cancel_reconciles_state` | **PASS** | `allow_extractive_fallback=False` 严禁回退；取消即停发包且 Job/Summary 状态一致 |
| **IT17** | IC06 分片检查点恢复 | `test_integration_engine_concurrency_agent.py::test_durable_partition_checkpoint_resume_skips_saved_partition` | **PASS** | 新 claim 跳过已落盘分片，零重复调用，预算核销一致 |
| **IT18** | IC06 竞争发布围栏 | `test_integration_engine_concurrency_agent.py::test_concurrent_publish_and_source_mutation_races_under_real_pg_sessions` | **PASS** | 双 PG Session + Barrier，仅 1 条 `is_current=True`，过期 claim 禁写任何状态 |
| **IT19** | IC06 源变更/取消竞态 | 同上 + `test_v2_concurrency_runtime.py` | **PASS** | 验证后发布前源编辑/删除/新增或取消按确定性锁序严格线性化 |
| **IT20** | IC06 既有安全与回归 | `test_v2_concurrency_runtime.py`, `test_v2_evidence_lifecycle.py`, `test_security_isolation.py` | **PASS** | 原子审核 409、旧引用修复、删除可见性与原始 RAG 全绿 |
| **IT21** | IC07 真实 Agent 路由 | `test_integration_engine_concurrency_agent.py::test_superagent_routing_trace_fallback_and_handoff_security` + `test_ic07` | **PASS** | 对话与 Worker/工具均透传 `summary_routing_trace` 并保留原始分片引证 |
| **IT22** | IC07 关闭与降级回退 | 同上 + `test_v2_hierarchical_retrieval.py` | **PASS** | 关闭/驳回/过期/跨项目摘要零额外路由模型调用，保持原始混合检索等价 |
| **IT23** | IC07 交接权限与防篡改 | 同上 + `test_agent_handoff.py` | **PASS** | viewer 403、客户端篡改 excerpt 422、版本漂移检测与草稿审核边界全部通过 |
| **IT24** | UI 生产端到端旅程 | Chromium Playwright `e2e/knowledge-center.spec.ts` + `SummaryBackfillModal` 续跑/409 绑定 | **PASS (Chromium)** | 真实前后端 17.5s 通过，零页面/控制台错误 |
| **IT25** | UI 健壮性与主题响应式 | 同上 + 前端 `eslint`/`tsc`/`18/18` 单测/`vite build` | **PASS (Chromium)** | 终态停止轮询、无被动付费调用、桌面/移动端与主题 intact；Firefox/WebKit 归入 IT28 |
| **IT26** | 最终代码 SHA 全量门禁 | `python3 scripts/quality_gate.py` @ `20029b3` | **PASS** | **11/11 PASS，367/367 pytest PASS，exit code 0** |
| **IT27** | 迁移与部署兼容性 | 质量门禁第 9/10 项 + `test_migration_compat.py` | **PASS** | 单一 head、零新增表（103 张）、升降级与生产配置校验全通过 |
| **IT28** | 授权服务器 Staging 验收 | `server-acceptance.md` (S01–S11) | **NOT RUN** | 跨进程 RQ 硬杀、真实批准模型、混合负载、TLS/SSE 与全浏览器矩阵待授权 Staging 执行 |
