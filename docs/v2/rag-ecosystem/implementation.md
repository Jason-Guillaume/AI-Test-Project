# RAG 生态集成与检索就绪实施报告（RAG-0 ~ RAG-6）

> **基线提交**：`rebuild/v2 @ 766f9b0ab20027948b38281e24a513da58ce029a`  
> **特性分支**：`feature/rag-ecosystem-integration`  
> **架构边界**：严格限定在知识库引擎、模型中心适配、检索诊断 UI 与 Agent 知识接入边界内；未改动流水线调度、Codeup、Allure、飞书通知、审计 UI 或无关模块。

---

## 1. 分阶段实施概览

### RAG-0 / RAG-1：模型配置、真实能力探针与有效绑定解析
- **只读模型解析与类型隔离**（[model_lookup.py](../../../backend/app/modules/knowledge/model_lookup.py)）：
  - 沿用 SQLAlchemy Core 只读视图保持 `knowledge` 对 `agents` 零反向导入（`import-linter` 3/3 通过）；
  - 增加供应商字段继承（`base_url`、`encrypted_api_key`、`extra_headers`）、组织默认查询 `get_org_default_model_config` 与 `model_kind` 强校验（错类型返回 `400 MODEL_KIND_MISMATCH`，停用返回 `400 MODEL_DISABLED`，跨组织返回 `404`）；
  - 实现 `compute_embedding_fingerprint`（基于 `provider | endpoint | model_id | dim | preprocessing_version` 的确定性 SHA-256 指纹）。
- **受控出站协议适配与实测探针**（[embedding.py](../../../backend/app/modules/knowledge/embedding.py)、[reranking.py](../../../backend/app/modules/knowledge/reranking.py)、[model_probe.py](../../../backend/app/modules/agents/model_probe.py)、[model_center.py](../../../backend/app/modules/agents/model_center.py)）：
  - 全量出站请求切换至 `app.core.outbound_http.build_guarded_client` 执行 SSRF/白名单防护；
  - 同时支持 OpenAI-Compatible `/embeddings` + 标准 `/rerank` 与 Hugging Face TEI 原生 `/embed` + `/rerank`；
  - 校验返回条数、有限浮点值（拒绝 `NaN`/`Inf`）、一致维度、下标范围与去重；提取脱敏 `X-Request-ID` 与实测延迟并持久化至 `model_configs.capability_probe_json`；
  - 默认未配置态显式返回 `keyword_only`（`vector_available=False`），Rerank 未配置返回 `skipped_unconfigured`，严禁将词面打分伪装为真实重排成功；`test_double` 严格限制在 `ENVIRONMENT == "test"`。
- **项目级免密钥模型测试与生效态诊断**（[kb_ops.py](../../../backend/app/modules/knowledge/kb_ops.py)、[kb_diagnostics.py](../../../backend/app/modules/knowledge/kb_diagnostics.py)）：
  - 新增 `GET /projects/{project_id}/knowledge/models` 与 `POST /projects/{project_id}/knowledge/models/{model_id}/test`，允许项目成员在知识库设置内直接选型与测连通性，零密钥重复录入与零明文回显；
  - 变更 KB Embedding 绑定或组织默认变更时，自动检测指纹漂移并标记 `rebuild_required=True`，冻结当前活跃代际不混用向量空间。

### RAG-2 / RAG-3：Docling HybridChunker、Token 预算感知分块与安全代际重建
- **Docling Serve v1 适配与精确 Token 计量**（[docling_adapter.py](../../../backend/app/modules/knowledge/docling_adapter.py)、[parsers_structured.py](../../../backend/app/modules/knowledge/parsers_structured.py)、[chunking.py](../../../backend/app/modules/knowledge/chunking.py)）：
  - 接入 Docling Serve `/v1/chunk/hybrid/file` 与 `/v1/convert/file`，完整保留 `headings`、`page_numbers`、`num_tokens`、`doc_items`（`self_ref` / `label` / `prov`）溯源；
  - OpenAPI 解析补充 `requestBody` 与 `responses` 契约结构保护；Excel/CSV 保留分批表头；
  - 使用 `tiktoken` 精确计量含 `[section_path]\n` 前缀在内的总 Token 数，强制切分确保零静默截断；
  - 提供 `POST /projects/{project_id}/knowledge/bases/{kb_id}/chunk-preview` 实时分块预览接口。
- **持久化 RQ 队列与安全代际重建**（[indexing.py](../../../backend/app/modules/knowledge/indexing.py)、[chunk_persistence.py](../../../backend/app/modules/knowledge/chunk_persistence.py)、[index_rebuild.py](../../../backend/app/modules/knowledge/index_rebuild.py)、[rq_worker.py](../../../backend/app/workers/rq_worker.py)）：
  - 注册 `knowledge_index` 与 `knowledge_rebuild` 处理器到全局 `execution_engine` 与独立 `rq_worker`，替代大文档进程内 `BackgroundTasks`；
  - 增量向量复用要求 `(content_hash, embedding_fingerprint)` 双匹配，杜绝同维度不同模型误复用；
  - 批量重建前必须调用 `GET .../rebuild-preview` 并显式确认 `confirmed=true`；重建过程按 `batch_size` 分批暂存 `next_generation`（`is_active=False`），支持心跳续租、取消检测与代际围栏，全量校验通过后原子切换活跃代际并安全退役旧切片；失败或取消时自动回滚清理暂存代际，旧活跃索引全程在线可检索。

### RAG-4：混合检索正确性、异构分组召回与全阶段诊断
- **严格指纹+代际召回与多库分组**（[retrieval_recall.py](../../../backend/app/modules/knowledge/retrieval_recall.py)、[retrieval_vector.py](../../../backend/app/modules/knowledge/retrieval_vector.py)）：
  - 召回前先鉴权目标活跃知识库与各自冻结 `active_index_generation`；
  - 多库异构模型按 `(model_config_id, frozen_fingerprint)` 分组，每组仅调用 1 次 Query Embedding，SQL 强过滤 `embedding_dim` + `embedding_fingerprint` + `index_generation`，跨项目与不兼容覆盖均零误召回；
  - 独立统计 `vector_coverage_ratio`，零向量命中不误报向量索引成功。
- **官方 RRF 与重排尾部治理**（[retrieval_fusion.py](../../../backend/app/modules/knowledge/retrieval_fusion.py)、[retrieval.py](../../../backend/app/modules/knowledge/retrieval.py)）：
  - 对齐 `pgvector-python/examples/hybrid_search/rrf.py` 实现加权 RRF，分离 `rrf_score`、`vector_score`、`keyword_score`、`rerank_score` 与自然语言 `score_explanation`；
  - 严格校验 Rerank 返回下标与完整性，尾部未重排项按 RRF 序置于已重排项之后；支持 `degrade` / `strict` 策略与分阶段耗时（`query_embedding_ms` / `vector_recall_ms` / `keyword_recall_ms` / `fusion_ms` / `rerank_ms` / `total_ms`）。
- **精确错误码分词增强**（[text_processing.py](../../../backend/app/modules/knowledge/text_processing.py)）：保留完整下划线标识符（如 `ERR_PAY_409`、`RISK_001`）避免 `jieba` 拆碎导致公共前缀误匹配。

### RAG-5：知识库与模型中心可用性及诊断前端
- **类型契约升级**：导出最新 `frontend/openapi.json` 并通过 `npm run gen:api` 生成强类型 `frontend/src/api/schema.d.ts`。
- **知识库页改造**（[KnowledgeBasePage.tsx](../../../frontend/src/domains/knowledge/pages/KnowledgeBasePage.tsx) 及 4 个职责单一子组件）：
  - 切换 `POST /projects/{project_id}/knowledge/search` 获取全量诊断与分阶段耗时（后端保留 `GET` 向后兼容）；
  - 补齐「文档与切片」（独立解析/词/向量标签、批量软删/恢复/重试、切片溯源抽屉）、「检索诊断与策略对比」（降级告警、引用复制、原文检查、双策略并排对比）与「知识库配置」（健康覆盖度、授权模型绑定与在线探针测试、基础/折叠高级参数、分块预览、影响预览确认重建），并遵循 `viewer`/`tester` 权限差异。
- **模型管理页增强**（[ModelsManagementPage.tsx](../../../frontend/src/domains/admin-ai/pages/ModelsManagementPage.tsx)）：增加 `chat`/`embedding`/`rerank` 类型筛选、TEI 协议选项、探针健康态与维度标签，如实呈现探针成功/失败结果。

### RAG-6：Agent 知识检索集成与 Langfuse 脱敏观测
- **策略感知与 Token 预算装配**（[task_context.py](../../../backend/app/modules/agents/task_context.py)、[worker_helpers.py](../../../backend/app/modules/agents/worker_helpers.py)、[platform_tool_handlers.py](../../../backend/app/modules/agents/platform_tool_handlers.py)）：
  - 移除硬编码 `top_k=5` 与 `query[:300]` 机械截断，改用知识库配置的检索策略与 `DEFAULT_RAG_CONTEXT_TOKEN_BUDGET=2400` Token 感知装配、来源去重与完整 Citation 保留；
  - Worker 任务事件 `tool.completed` 完整暴露 `retrieval_mode`、`vector_status`、`rerank_status`、`degraded_reason`、`embedding_model`、`rerank_model`、`stage_timings_ms`。
- **Langfuse 安全脱敏**（[observability.py](../../../backend/app/core/observability.py)）：默认经 `redact_sensitive_data` 脱敏并拦截 `content`/`raw_text`/`api_key` 等敏感字段，禁止未经授权外发知识库原文或凭据。

---

## 2. 工程规模与质量门禁治理

- 严格遵守 `docs/coding-conventions.md` 与 `scoped-engineering` 约束：
  - 所有后端 Python 业务文件 <= 400 行、单函数 <= 80 行、圈复杂度 <= 15；
  - 所有前端 Page <= 300 行、组件 <= 250 行、API 服务 <= 300 行；
  - 零新增物理表、零跨模块反向依赖、零循环依赖、零违禁依赖。
