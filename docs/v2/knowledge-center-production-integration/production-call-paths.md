# Knowledge Center V2 生产调用链与并发协议（Production Call Paths）

> **对应实现 SHA**：`20029b3fb5e52cfad73bd202ef2fb089b6bd7212`

## 1. 文档上传 / 索引 / 已提交投影 -> 自动摘要链路（IC04）

```text
Frontend knowledgeApi.uploadDocument(async_index=true)
  -> POST /api/v1/projects/{pid}/knowledge/documents/upload
  -> document_lifecycle.upload_document()
     -> schedule_or_run_index(async_index=True, trigger_event="document_uploaded", source_or_scope_changed=True)
        -> execution_engine.submit_job(job_type="knowledge_index", queue="atp_background")
        -> [返回 HTTP 201；请求侧严禁提前调用 auto_scheduler，零未授权摘要调用]
  -> RQ Worker (atp_background) -> index_rebuild.execute_knowledge_index_job()
     -> 校验 doc 未删除且版本未过期
     -> indexing.index_document_pipeline() -> 返回 (projection_revision, projection_changed)
     -> [同事务原子写意图] auto_scheduler.record_auto_summary_intent(doc, state="pending")
     -> db.commit()
     -> [提交后幂等派发] auto_scheduler.schedule_auto_summary_after_commit()
        -> 幂等键：auto-ksum:{pid}:{doc_id}:v{ver}:{proj_rev[:16]}:{hash[:12]}:{cat}
        -> jobs.enqueue_summary_job(..., internal_auto_summary=True, trigger_source="auto_summary")
        -> 成功写 state="dispatched" + job_id；失败写 state="dispatch_failed"（绝不导致上传/索引失败）
  -> 崩溃补偿：auto_scheduler.reconcile_pending_auto_summaries(db, pid)
     -> 仅扫描 auto_summary_intent.state in ("pending", "dispatch_failed")，绝不回填存量历史文档
```

同步路径（`create_document`、`update_document`、`reparse_or_reindex_document(reparse_from_artifact=True)`、`retry_failed_documents`、`business_sync.sync_business_assets`）遵循完全相同的「同事务记录 `auto_summary_intent` → `db.commit()` → 提交后调用 `schedule_auto_summary_after_commit()`」协议；纯未变 `reindex_unchanged` 不写意图、不触发摘要。

## 2. 摘要预览 / 提交 / 续跑 / Worker / 预算 / 检查点 / 围栏发布链路（IC01–IC03, IC05–IC06）

```text
POST /api/v1/projects/{pid}/knowledge/summary-jobs/preview (零 LLM 调用)
  -> jobs.preview_summary_job() -> manifest.resolve_scope_plan()
  -> 返回 ScopePlan (manifest_digest, total_authorized, selected_count, remaining_count, budget_plan)

POST /api/v1/projects/{pid}/knowledge/summary-jobs
  -> jobs.enqueue_summary_job()
     -> 校验 expected_manifest_digest（失配返回 409 MANIFEST_DIGEST_MISMATCH + 刷新详情）
     -> 冻结 budget_policy + 模型单价至 Job.effective_config_json["budget_policy"]
     -> 写入完整 ScopePlan (v2) 至 KnowledgeSummary.source_manifest_json 与 Job.payload
     -> 写入 ContinuationState 至 Job.payload["continuation"]（root_job_id / parent_job_id）
     -> execution_engine.submit_job(job_type="knowledge_summary", queue="atp_background")

POST /api/v1/projects/{pid}/knowledge/summary-jobs/{job_id}/continue
  -> jobs.continue_summary_job()
     -> continuation.resolve_parent_continuation() 校验 frozen_manifest_digest（漂移返回 409 SCOPE_MEMBERSHIP_DRIFTED）
     -> 同 (root_job_id, after_document_id) 幂等返回已有 Job
     -> 继承父/根任务累计已消耗预算，入队下一批（cap <= 20）

RQ Worker (atp_background) -> worker.handle_knowledge_summary_job(ctx)
  1. Phase 1 (_snapshot_job_inputs)：
     -> 校验 ctx.verify_ownership(db) 与取消标志
     -> 若 trigger_source == "auto_summary"，二次复核 auto_summarize、模型启用与源文档活跃性
     -> 从 Job.usage_json (+ 父任务累计快照) 水合唯一 Job 级 SummaryBudgetLedger
     -> 加载匹配签名的既有分片检查点 checkpoints
  2. Phase 2 (无 DB 锁纯执行，统一委托 engine.py)：
     -> section / document / topic / base 全部经 engine.summarize_section / summarize_document / summarize_aggregate
     -> 每次出站前 model_binding.call_summary_llm(require_budget_ledger=True)：
        - 缺失 ledger 直接 fail-closed
        - max_cost_usd > 0 且定价未知直接阻断（pricing_unknown）
        - 超上下文窗口发包前拦截（input_too_large）
        - 预留 -> 短事务 SELECT Job FOR UPDATE 持久化 Job.usage_json -> 发包 -> 核销或保留 uncertain_*
     -> 永久错误（4xx/auth/validation）不重试；退避尊重剩余墙钟与 cancel_check
     -> 单分片完成 -> checkpoints.save_partition_checkpoint(SELECT Job FOR UPDATE + verify_ownership) + ctx.heartbeat()
     -> 预算耗尽立即短路退出并保留已完成有效证据；partial 子级证据保留不丢弃
  3. Phase 3 (publication.publish_summary_revision)：
     -> 严格按全局锁序发布；若遇 fenced 立即中止剩余 plan 且禁写任何状态
     -> 返回 JobExecutionOutcome 时合并（而非覆盖）Job.result_summary["checkpoints"] 与 ["continuation"]
     -> 若 auto_continue=True 且有剩余批次且未取消/未超预算/无漂移，提交后排入下一批 RQ 子任务
```

## 3. 全局确定性锁序与崩溃窗口说明（IC06）

- **全局确定性锁序**（`publication.publish_summary_revision` 与 `jobs.cancel_summary_job` 严格一致）：
  1. `Job` (`SELECT ... FOR UPDATE`) — 校验 `claim_token`、`attempt_no`、`lease_expires_at`、`cancel_requested`
  2. `pg_advisory_xact_lock(scope)` — 多作用域按 `(scope_type, scope_key)` 升序获取
  3. 源对象与 `KnowledgeSummary` (`SELECT ... FOR UPDATE ORDER BY id ASC`) — 重验实时 `compute_live_manifest_hash`、源可见性与 `reused_children` 精确修订/审核态
- **取消与发布线性化**：取消先赢锁序则置 `cancel_requested=True` 并阻止发布；发布先提交则取消不可回滚已提交修订，双方状态真实一致。
- **外部计费崩溃窗口披露**：在「Provider 已接受出站请求并计费」与「本地收到响应并写入 `Job.usage_json`」之间发生进程硬杀时，无法保证外部 Provider 的 exactly-once 计费；本实现在发包前先持久化预留，异常/超时后保守保留在 `uncertain_calls`/`uncertain_tokens` 中（不归零），避免超预算重放。

## 4. SuperAgent 摘要辅助检索与交接闭环链路（IC07）

```text
SuperAgent Entry Points:
  - conversation_service / supervisor_service / task_planner / worker_model / worker_helpers
    -> task_context.task_knowledge_with_diagnostics()
  - worker toolset / runtime / streaming
    -> toolset_builder._enforce_knowledge_tool_scope() -> platform_tool_handlers.handle_search_knowledge()

Policy Resolution (默认关闭 False / approved_only):
  explicit override (受授权约束) > page_context > agent execution_policy > team snapshot > KB retrieval_config_json > OFF

Execution & Trace:
  -> KnowledgeService.agent_search(KnowledgeSearchRequest(use_summary_routing, summary_trust_policy))
  -> retrieval_routing（有界摘要提示，零额外 LLM 调用；原始混合检索始终覆盖全授权范围，原始分片为唯一权威证据）
  -> 有界 summary_routing_trace（仅含 summary_id/revision/status/candidate_count，无正文/密钥）写入：
     - rag_diagnostics["summary_routing_trace"]
     - rag.retrieval.completed 事件
     - tool.completed 事件 (search_knowledge)
     - TraceRecorder (rag.search.completed)

Handoff Closure:
  Frontend KnowledgeHandoffActions -> POST /knowledge/handoff/preview
    -> PageContext.setHandoffDraft({action_key, access_mode, manifest_digest, prefilled_prompt, context_refs})
    -> SuperAgentPanel 预填输入框（不自动发送），发送时随 page_context 携带 handoff_action_key & handoff_manifest_digest
    -> Backend agents/context_resolver.py：
       1. 重验 handoff_action_key 角色权限（viewer 发起 draft_generation -> 403 HANDOFF_ACTION_FORBIDDEN）
       2. 拒绝客户端夹带 excerpt 原文（-> 422 HANDOFF_CLIENT_EXCERPT_FORBIDDEN）
       3. 重新从 DB 读取文档/章节并校验 live manifest_digest（版本漂移显式标记 stale_warning / handoff_manifest_drift）
```
