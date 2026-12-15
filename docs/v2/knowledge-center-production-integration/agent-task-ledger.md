# Knowledge Center V2 生产路径集成 — 共享契约与任务台账

> **工作分支**：`feature/knowledge-center-production-integration`  
> **基线 HEAD**：`cced3820c12f7fa5fd77a4d520cc0e84f7ef7102`（实现基线 `a3829f60c2925d4e8d226a43bda7304f7061a2a4`）  
> **祖先校验**：Runtime Reliability `dbaf70d` + Knowledge Center V1 `5e7570c` 均已确认  
> **原生子代理模式**：已通过原生 Subagents 初始化 3 个专业子代理（`agent_a_summary_runtime`、`agent_b_lifecycle_agent`、`agent_c_integration_qa`），由 Lead 统筹契约与最终集成。

## 1. 文件所有权台账（严禁越界编辑）

| 角色 | 负责范围 | 独占主写目录 / 文件 |
|---|---|---|
| **Lead** | 共享契约、跨模块集成、OpenAPI/TS 生成、迁移与最终发布 | `backend/app/modules/knowledge/summaries/schemas.py`, `backend/app/modules/knowledge/summaries/router.py`, `frontend/openapi.json`, `frontend/src/shared/api/schema.d.ts`, `docs/v2/knowledge-center-production-integration/*`, `docs/v2/knowledge-center-v2/*`（勘误） |
| **Agent A** (`agent_a_summary_runtime`) | IC01, IC02, IC03, IC05, IC06 | `backend/app/modules/knowledge/summaries/{jobs,manifest,worker,engine,partitioner,budget,model_binding,review,visibility}.py` |
| **Agent B** (`agent_b_lifecycle_agent`) | IC04, IC07 | `backend/app/modules/knowledge/{document_lifecycle,document_maintenance,index_rebuild,indexing,business_sync,retrieval,retrieval_routing,schemas,schemas_search}.py`, `backend/app/modules/knowledge/summaries/auto_scheduler.py`, `backend/app/modules/knowledge/integrations/handoff.py`, `backend/app/modules/agents/{task_context,platform_tool_handlers,context_resolver,context_manifest,context_partitioner,tool_registry,toolset_builder,worker_helpers,worker_model,conversation_service,supervisor_service,task_planner}.py`, 相关前端组件（契约冻结后） |
| **Agent C** (`agent_c_integration_qa`) | IC08, IT01–IT27 独立验收 | `backend/tests/knowledge/*`, `frontend/e2e/*`, 基准测试脚本与测试证据草稿 |

## 2. 冻结共享契约（Wave 0 结论）

### 2.1 数据库与迁移决策
- **零新增业务表（保持 103 张表不变），零破坏性列变更**。
- 复用现有 JSONB 与关系字段：`Job.{parent_job_id, root_job_id, effective_config_json, usage_json, payload, result_summary}`、`KnowledgeSummary.{source_manifest_json, input_manifest_hash, usage_json, coverage_processed, coverage_total}`、`KnowledgeDocument.metadata_json`、`KnowledgeBase.{summary_config_json, retrieval_config_json}`。

### 2.2 `ScopePlan` / `source_manifest_json`（v2，向后兼容 v1）
- `manifest_version`: `2`
- `scope_type`, `scope_key`, `scope_mode` (`"full_scope"` | `"explicit_subset"`)
- `filters`: `{knowledge_base_id, category, explicit_doc_ids, section_id}`
- `total_authorized`: `int`（全量授权文档/章节数，作为聚合真实分母）
- `selected_count`: `int`、`remaining_count`: `int`、`batch_size`: `int`、`continuation_available`: `bool`
- `cursor`: `{after_document_id, next_after_document_id, batch_index, total_batches}`
- `all_members`: 全量授权成员轻量元数据（`doc_id`, `version`, `content_hash`, `projection_revision`, `category`）
- `documents`: 当前批次选中成员
- `reused_children`: 精确绑定的已复用子摘要清单（`summary_id`, `revision_number`, `scope_key`, `document_version`, `projection_revision`, `review_status`, `verification_status`）
- `manifest_digest`: 全量授权成员与配置指纹 SHA256；`SummaryJobCreateRequest.expected_manifest_digest` 不一致时返回 `409 Conflict`（含最新 `manifest_digest` 与成员计数供前端刷新）。

### 2.3 `ContinuationState` 与续跑协议（IC03）
- 端点：`POST /projects/{project_id}/knowledge/summary-jobs/{job_id}/continue`（可选 body：`{auto_continue?: bool, budget_override?: ...}`），同时 `SummaryJobCreateRequest` 支持 `after_document_id`, `parent_job_id`, `auto_continue`, `expected_manifest_digest`。
- `ContinuationState` 存于 `Job.payload["continuation"]`、`Job.result_summary["continuation"]` 并通过 `SummaryJobOut.continuation` 暴露：
  `{run_id, root_job_id, parent_job_id, next_job_id, scope_key, frozen_manifest_digest, batch_index, total_batches, batch_size, after_document_id, next_after_document_id, total_authorized, processed_documents, completed_doc_ids, failed_doc_ids, partial_doc_ids, remaining_count, continuation_available, auto_continue, membership_drifted}`。
- 幂等性：相同 `(root_job_id, after_document_id)` 重复续跑请求返回已存在 Job；成员漂移时拒绝继续作为全量当前态发布，并保留原有有效 `is_current=True` 摘要。

### 2.4 `BudgetState` 与生产强制预算门禁（IC01）
- `Job.effective_config_json["budget_policy"]` 在入队时冻结有效预算策略与模型定价元数据。
- `model_binding.py` 生产模式强制 `budget_ledger` 非空（fail closed）；`max_cost_usd > 0` 且模型定价未知时阻断付费调用。
- 每次 outbound provider 请求前预留（短期独立事务 `SELECT Job FOR UPDATE` 持久化至 `Job.usage_json`），请求后核销或保留 `uncertain_calls`/`uncertain_tokens`；重启/重试/续跑从 `Job.usage_json`（及父任务累计用量）水合，绝不重置预算。
- 预算耗尽立即短路退出分片循环，返回带 `budget_exhausted` 原因的 `partial`/`failed` 结果，保留已完成证据。

### 2.5 `CheckpointRecord` 与 `PublicationFence` 锁序（IC05 & IC06）
- `Job.result_summary["checkpoints"][str(summary_id)]`:
  `{meta: {input_manifest_hash, model_fingerprint, prompt_version, output_schema_version}, partitions: {<unit_key>: {unit_kind, payload, usage, completed_at}}}`。
- `worker.py` 退出返回的 `JobExecutionOutcome.result_summary` 必须合并而非覆盖 `checkpoints` 与 `continuation`。
- **全局确定性锁序（防死锁）**：
  1. `Job` (`SELECT ... FOR UPDATE`) — 校验 `claim_token` / `attempt_no` / `lease_expires_at` / `cancel_requested`
  2. `pg_advisory_xact_lock(scope)` — 多作用域按 `scope_key` 升序
  3. 源对象与 `KnowledgeSummary` (`SELECT ... FOR UPDATE`, `id ASC`) — 重验实时 `compute_live_manifest_hash`、源可见性与复用子摘要状态
- `cancel_summary_job` 与 `publish_summary_revision` 均遵守上述锁序，保证取消与发布严格线性化；过期 Worker 遇 `fenced` 立即退出，严禁回写任何状态。

### 2.6 已提交投影生命周期与自动摘要契约（IC04）
- `index_document_pipeline` 返回 `projection_revision` 和 `projection_changed`。
- 投影写入与 `KnowledgeDocument.metadata_json["auto_summary_intent"]` 原子同事务提交（仅在内容/投影/分类变化且非删除/非纯未变 reindex 时写入 `state="pending"`）。
- `db.commit()` 后在所有路径（同步写入、异步 `execute_knowledge_index_job`、`reparse`、`retry_failed`、`business_sync`）统一调用 `schedule_auto_summary_after_commit(...)`，成功后置 `state="dispatched"`，失败置 `state="dispatch_failed"` 且不影响文档上传/索引成功结果。
- 幂等键包含 `projection_revision`：`auto-ksum:{project_id}:{doc_id}:v{ver}:{proj_rev}:{hash[:12]}:{cat}`。
- `enqueue_summary_job` 支持受限内部服务上下文（`internal_auto_summary=True`，绑定 `project_id` + 校验 `auto_summarize=True` + 记录 `created_by`）；Worker 执行前二次复核开关、模型启用状态与源可见性。
- `reconcile_pending_auto_summaries(db, project_id, ...)` 仅补偿 `auto_summary_intent.state in ("pending", "dispatch_failed")` 的文档，绝不回填历史存量文档。

### 2.7 SuperAgent 摘要辅助检索与交接闭环契约（IC07）
- `RetrievalConfig` 增量字段：`use_summary_routing: bool = False`、`summary_trust_policy: Literal["approved_only", "verified_or_approved"] = "approved_only"`（默认关闭）。
- 优先级：显式请求参数 > Agent/Team/PageContext 策略（受项目授权约束） > `KnowledgeBase.retrieval_config_json` > 默认关闭。
- `task_context.py` 与 `platform_tool_handlers.py` 统一透传并记录有界 `summary_routing_trace` 至 `rag.retrieval.completed`、`tool.completed` 与 `TraceRecorder`；原始分片始终作为唯一权威证据（`UNTRUSTED_KNOWLEDGE`），路由降级时零额外 LLM 调用回退原始混合检索。
- 前端 `PageContext` 承载 `handoffDraft`，`KnowledgeHandoffActions` 填充提示词与 `handoff_manifest_digest` / `handoff_action_key`；后端 `context_resolver.py` 重验角色权限（`viewer` 禁止 `draft_generation` -> 403）与版本漂移，且拒绝客户端篡改的 excerpt。

## 3. 波次执行记录（终态）
- **Wave 0（基线核查与契约冻结）**：验证祖先链（`dbaf70d` + `5e7570c`）与基线 `cced382`；Agent A / B 完成只读调用链侦察；冻结共享契约与零新表方案；Agent C 编写 `test_production_integration_baseline.py` 并在纯净基线上硬复现 5/5 集成缺陷（0 passed / 5 failed）。
- **Wave 1（三轨并行实施）**：Lead 先更新共享契约 `summaries/schemas.py` 与 `summaries/router.py`；Agent A 实施 IC01–03/IC05–06（新增 `checkpoints.py`、`continuation.py`、`publication.py`、`snapshots.py`、`synthesis.py`）；Agent B 实施 IC04/IC07（后端生命周期/SuperAgent 链路及 `PageContext`/`KnowledgeHandoffActions`/`SuperAgentPanel`）。
- **Wave 2（联调与独立 QA）**：Lead 导出最新 `frontend/openapi.json` 并重生成 `frontend/src/api/schema.d.ts`，接入 `SummaryBackfillModal.tsx` 续跑与 409 刷新，修补 `KnowledgeSettingsPanel.tsx` 新字段；隔离测试库全量 `tests/knowledge/` 53/53 通过。Agent C 编写并执行 IT01–IT23（3 个测试文件 + 1 个 helper），独立发现并上报 P0 级「跨文档 `section_key` 检查点键碰撞」缺陷。Agent A 写入 `doc:{id}:sec:{id}` 修复时遇瞬时 429 配额上限，由 Lead 复核命名空间并接手复测，19/19 IT01–IT23 全绿。
- **Wave 3（浏览器与基准验收）**：运行 305 文档 / 2,141 章节基准（0 LLM calls，Peak RSS 393.53 MB）与 Chromium Playwright 真实前后端 `e2e/knowledge-center.spec.ts`（17.5s PASS）。
- **Wave 4（发布冻结与全量门禁）**：首次提交 `af5bd91` 后全量门禁检出 2 处既有 Agent `SimpleNamespace` 兼容属性与 3 处格式/行数小项；Lead 一次性修补并固化不可变实现 SHA `20029b3`，全量门禁 11/11 & 367/367 PASS，随后提交证据文档 `550fe25` 并推送至 `origin/feature/knowledge-center-production-integration`。
- **Final Budget Safety Closure（F01–F08，基于 `550fe25`）**：
  - 1 名实现代理（`agent_a_summary_runtime`）完成 F01–F07 10 个后端运行时文件精准修复；
  - 1 名独立 QA 代理（`agent_c_integration_qa`）编写并运行 `test_budget_safety_closure.py`（7/7 PASS，31/31 全套件集成测试 PASS）并发现 `persist_job_budget_snapshot` 取消/租约校验顺序瑕疵；
  - Lead 修复该校验顺序并固化最终不可变代码 SHA `ef240049d904aa6b63d87a5b09492fee3c469cd6`；在该 SHA 上零改动运行 `caffeinate -i python3 scripts/quality_gate.py`，**11/11 PASS、374/374 pytest PASS（exit code 0）**；随后完成 F08 纯证据文档更新并推送特性分支供评审。

