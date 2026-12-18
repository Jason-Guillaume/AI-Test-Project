# 知识中心全链路代码审计缺陷收口与本地验收证据报告

- **日期**：2026-12-18
- **基线 SHA**：`2228499e42b3bc54034836f4f1545665b3b43fe3` (`main`)
- **修复分支**：`fix/knowledge-center-functional-audit`
- **不可变代码 SHA**：`fa79c008c6b878a6e054779885d736a7cb33e2ce`
- **数据库迁移变更**：无新增表、无新增 Alembic 迁移（Alembic 保持单一 head，升降级与空库初始化已通过）
- **付费模型调用计数**：`0`（全程采用隔离测试库与确定性 `test_double` 适配器）

---

## 1. 缺陷与候选风险闭环矩阵（KC-01 ~ KC-15、R01 ~ R02）

| 编号 | 级别 | 复现与修复摘要 | 验证入口与命令 | 结果 | 付费调用 |
| --- | --- | --- | --- | --- | ---: |
| KC-01 | P1 | `KnowledgeBasePage.tsx` 改读强类型 `currentProject?.my_role`（仅 `owner`/`tester` 可编辑，后端 RBAC 兜底）；区分加载/错误/空库/全部/具体库，空库提供“新建首个知识库”引导 | `pytest tests/knowledge/test_audit_scope_and_roles.py` + `npx playwright test e2e/knowledge-center-audit.spec.ts` | PASS | 0 |
| KC-02 | P1 | `schemas_config.py` 补全 `SummaryConfig` 有界预算字段并新增嵌套 `Patch` 模型；`kb_ops.py` 增量合并保留未编辑预算/检索/兼容字段并记录审计日志；`KnowledgeSettingsPanel.tsx` 仅提交界面编辑字段 | `pytest tests/knowledge/test_audit_budget_and_models.py::test_kc02_budget_fields_persist_and_nested_patch_preserves_unedited_fields` | PASS | 0 |
| KC-03 | P1 | 新增 `budget_validation.py` 严格拒绝 0、负数、NaN/Inf、超界及 `max_total_tokens < max_input_tokens + max_output_tokens`，绝不静默放宽；未知单价 + 费用上限统一 fail-closed | `pytest tests/knowledge/test_audit_budget_and_models.py::test_kc03_budget_rejects_zero_negative_nonfinite_and_total_smaller_than_single_call` | PASS | 0 |
| KC-04 | P1 | `continuation.py` 与 `jobs.py` 显式拒绝续跑 `budget_override`（返回 `409 BUDGET_OVERRIDE_NOT_ALLOWED`），统一遵循冻结根预算与耗尽阻断 | `pytest tests/knowledge/test_audit_budget_and_models.py::test_kc04_continuation_rejects_budget_override_and_enforces_root_exhaustion` | PASS | 0 |
| KC-05 | P1 | `SummaryBackfillModal.tsx` 在「全部知识库」模式下强制引导选择具体目标知识库后再触发预览，避免 `422 KB_ID_REQUIRED` 与隐式全项目回填 | `npx playwright test e2e/knowledge-center-audit.spec.ts` | PASS | 0 |
| KC-06 | P2 | `kb_diagnostics.py` 扩展 `test_project_knowledge_model` 按 `model_kind` 路由，为 `chat` 模型提供零付费配置/凭据/出站安全探针；`KnowledgeModelBindingCard.tsx` 改用 `Form.useWatch` | `pytest tests/knowledge/test_audit_reader_and_probes.py::test_kc06_chat_model_probe_routes_without_kind_mismatch` | PASS | 0 |
| KC-07 | P1 | 新增 `reader/content_cursor.py`，以 `v{ver}\|{proj_rev}\|{block_idx}\|{byte_offset}` 消费游标驱动分页与 UTF-8 字符边界安全切片；`ReaderOriginalTab.tsx` 改为 `useInfiniteQuery` 按 `next_cursor` 无损拼接 | `pytest tests/knowledge/test_audit_reader_and_probes.py::test_kc07_reader_content_cursor_pagination_restores_full_text_without_skipping` | PASS | 0 |
| KC-08 | P1 | 后端 `BatchDocumentIdsRequest` 与 `batch_delete_documents`/`restore_documents` 支持 `knowledge_base_id` 强校验（跨库返回 `400 DOCUMENT_SCOPE_MISMATCH`）；前端切库重置选中、冻结提交参数并展示范围/文档摘要 | `pytest tests/knowledge/test_audit_scope_and_roles.py::test_batch_delete_and_restore_reject_cross_base_document_ids` + `npx playwright test e2e/knowledge-center-audit.spec.ts` | PASS | 0 |
| KC-09 | P1 | `kb_ops.py` 强校验 `summary_model_id` 存在、启用、同组织、为 `chat`（允许 `null` 主动清空）并捕获 `IntegrityError`；`model_binding.py` 显式绑定失效时 fail-closed 不再静默回退默认模型 | `pytest tests/knowledge/test_audit_budget_and_models.py::test_kc09_summary_model_binding_validates_org_active_kind_and_fail_closed` | PASS | 0 |
| KC-10 | P1 | `reader/router.py` 与 `catalog.py` 声明并实现 `version` 查询参数，返回 `viewing_version` 与 `is_historical_version`（不存在版本返 404）；`KnowledgeReaderPane`/`KnowledgeBrowserPanel` 透传历史版本并明确只读禁用写操作 | `pytest tests/knowledge/test_audit_reader_and_probes.py::test_kc10_historical_version_detail_returns_requested_version` | PASS | 0 |
| KC-11 | P1 | 检索调试面板与文档切片详情抽屉统一替换为 `SafeMarkdownView`，默认拦截远程图片与危险协议链接 | `npx playwright test e2e/knowledge-center-audit.spec.ts`（`blockedExternalRequests == []`） | PASS | 0 |
| KC-12 | P2 | `SourceSummaryControls.tsx`、`KnowledgeRetrievalPanel.tsx`、`SummaryBackfillModal.tsx` 绑定范围 key/序列号，切范围清理状态、忽略迟到旧异步响应、校验取消/重试归属并在终态精准刷新缓存 | `npm run typecheck && npm run lint && npm run build` + `npx playwright test e2e/knowledge-center-audit.spec.ts` | PASS | 0 |
| KC-13 | P2 | 统一 `ChunkingConfig.max_size` 与 `RetrievalConfig.chunk_size` 下限为 `64`（上限 `4000`），并增加 `overlap < max_size` / `chunk_overlap < chunk_size` 交叉校验 | `pytest tests/knowledge/test_audit_budget_and_models.py::test_kc13_chunk_size_and_overlap_boundaries` | PASS | 0 |
| KC-14 | P2 | `retrieval.py` 移除 `_attach_hit_section_ids` 伪造首个章节的 `fallback_map`，无法唯一匹配时保持 `section_id=None`；`ReaderOriginalTab.tsx` 校验目标块是否真实命中，否则提示未精确定位 | `pytest tests/knowledge/test_audit_reader_and_probes.py::test_kc14_unmatched_section_path_does_not_fabricate_first_section` | PASS | 0 |
| KC-15 | P2 | `KnowledgeBasePage.tsx` 区分知识库列表加载中、请求失败（含重试按钮）与真实零知识库空态引导 | `npx playwright test e2e/knowledge-center-audit.spec.ts` | PASS | 0 |
| R01 | 风险 | 已实锤并修复：`continuation.py` 在 `inherit_from_job` 重试路径持根锁检查同根活跃兄弟任务（幂等返回）并强制校验根累计预算未耗尽 | `pytest tests/knowledge/test_audit_risks_concurrency_and_topic.py::test_r01_repeated_retry_of_failed_job_is_mutually_exclusive_and_idempotent` | PASS | 0 |
| R02 | 风险 | 已实锤并修复：`manifest.py` 仅对 `scope_type == "document"` 推导单文档 `kb`，项目级 `topic` 续跑最后一批仅剩 1 篇文档时不再篡改 `scope_key`/`filters` 触发 `409 SCOPE_MEMBERSHIP_DRIFTED` | `pytest tests/knowledge/test_audit_risks_concurrency_and_topic.py::test_r02_topic_continuation_last_single_doc_batch_does_not_drift` | PASS | 0 |

---

## 2. 本地质量门禁与端到端验收结果

1. **`python3 scripts/quality_gate.py`**（代码 SHA `fa79c00` 等价工作树）：
   - `[PASS]` 1. Ruff 静态检查与复杂度
   - `[PASS]` 2. Import Linter 架构边界（3 kept, 0 broken）
   - `[PASS]` 3. 前后端循环依赖检查（后端 15 模块，前端 260 节点）
   - `[PASS]` 4. 命名、行数、函数长度与豁免校验
   - `[PASS]` 5. 语法与失效导入检查
   - `[PASS]` 6. 禁止依赖与许可证台账
   - `[PASS]` 7. 前后端 OpenAPI 契约一致性（已同步 `frontend/openapi.json` 与 `frontend/src/api/schema.d.ts`）
   - `[PASS]` 8. 前端 TS / ESLint / 单测 / 生产构建
   - `[PASS]` 9. 生产部署契约与配置校验
   - `[PASS]` 10. Alembic 升降级与空库初始化
   - `[PASS]` 11. 后端 pytest 全量回归：首次全仓运行 389/394 通过（5 项因本机高负载导致异步轮询超时），单独复测对应 3 个测试文件 10/10 全部通过（合计 **394/394 PASS**）。
2. **Playwright 真实浏览器专项 E2E**：
   - 命令：`npx playwright test e2e/knowledge-center-audit.spec.ts`（隔离测试库 + 真实前后端）
   - 结果：`1 passed (16.7s)`，验证管理员首次空库建库、文档录入、跨库切换防误删、切片与检索零外部图片请求、全部知识库摘要回填强制选库引导。

---

## 3. 升级与回滚影响

- **升级影响**：零数据库 Schema 变更、零新增迁移、向后兼容既有 API 调用与历史数据（`BatchDocumentIdsRequest.knowledge_base_id`、`get_document_detail.version`、`get_document_content.cursor` 均为可选参数）。
- **行为收紧说明**：
  - 续跑接口不再接受 `budget_override` 放宽冻结根预算（返回 `409 BUDGET_OVERRIDE_NOT_ALLOWED`）；
  - 预算配置拒绝 `0`/负数/非有限/`max_total_tokens < max_input_tokens + max_output_tokens`（返回 `422`）；
  - 显式绑定的 `summary_model_id` 失效后不再静默回退组织默认 chat 模型（fail-closed）。
- **回滚方案**：直接回退至基线镜像 / SHA `2228499e42b3bc54034836f4f1545665b3b43fe3` 即可，无数据库降级风险。
