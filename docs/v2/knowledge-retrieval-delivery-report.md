# AI-Test-Project V2 RAG 知识库与混合检索重构交付报告

> 分支：`refactor/knowledge-retrieval`（基于 `rebuild/v2` commit `229d859`）  
> 独立 Worktree：`/Users/a1/Desktop/ai-test-project-knowledge-retrieval`

---

## 1. 现状诊断与重构目标

重构前 `backend/app/modules/knowledge/service.py` 存在以下结构性缺陷：
- 文档分块仅做固定字符滑窗（500 字符），未识别标题层级、段落边界、PDF 页码或表格结构；
- 检索阶段将整个项目的 `knowledge_chunks` 全量拉入 Python 内存遍历计算词频余弦相似度，无数据库索引支撑；
- 虽文档声称使用 `pgvector`，但 ORM、Alembic 迁移与 `requirements.txt` 均未启用 `pgvector` 或 PostgreSQL 全文索引；
- 缺少项目级知识库配置、文档版本管理、上传/重解析/重索引/失败重试/回收站、业务资产授权同步、Embedding/Rerank 统一模型接入与来源引用协议。

本次重构在不引入第二套向量数据库、不引入 LangGraph、不强制安装 PyTorch 等重型机器学习依赖的前提下，基于 **PostgreSQL 16 + pgvector 0.8.7 + TSVECTOR GIN + pg_trgm + jieba** 完成了生产级知识库与混合检索模块建设。

---

## 2. 开源技术调研与选型论证

| 调研项目 | 仓库 | 许可证 | 采用方式 | 选型与取舍结论 |
| --- | --- | --- | --- | --- |
| **pgvector** | `pgvector/pgvector` | PostgreSQL License | `SDK_INTEGRATION` | 容器 `pgvector/pgvector:pg16` 已内置 `vector 0.8.7`，支持 HNSW 近似最近邻检索，直接复用主库避免维护第二套向量库。 |
| **pgvector-python** | `pgvector/pgvector-python` | MIT | `SDK_INTEGRATION` (`0.5.1`) | 官方 SQLAlchemy 2.x `Vector` 类型与 psycopg3 驱动无缝集成。 |
| **jieba** | `fxsjy/jieba` | MIT | `SDK_INTEGRATION` (`0.42.1`) | 纯 Python、兼容 Python 3.14；结合软件测试领域内置词典（幂等/验签/越权/契约测试等），驱动 PostgreSQL `to_tsvector('simple', ...)` 中文倒排索引。 |
| **pypdf / python-docx / openpyxl / PyYAML** | PyPI 官方库 | BSD-3-Clause / MIT | `SDK_INTEGRATION` | 轻量级成熟解析栈，分别支持 PDF（按页码提取）、Word（标题树+表格 Markdown 化）、Excel（多 Sheet+表头复用）、CSV、JSON 与 OpenAPI 契约展开。 |
| **FlagEmbedding** | `FlagOpen/FlagEmbedding` | MIT | `SERVICE_INTEGRATION`（可选本地按需加载） | 强依赖 PyTorch/Transformers，主服务不强装；优先通过统一 `ModelConfig` 调用兼容 OpenAI `/v1/embeddings` 与 `/v1/rerank` 的推理服务（如 Xinference/vLLM/TEI/SiliconFlow），同时保留 `provider="local_flagembedding"` 动态加载入口。 |
| **Docling** | `docling-project/docling` | MIT | `SERVICE_INTEGRATION`（可选） | 依赖重型视觉/OCR 栈，主服务不强装；已在 `parsers.py` 预留 `DOCLING_SERVE_URL` 外部 HTTP 适配入口，不可用时自动回退内置 `pypdf`。 |
| **RAGFlow** | `infiniflow/ragflow` | Apache-2.0 | **不迁移整套平台** | 架构含 Go/ES/MySQL/DeepDoc 完整平台，与 V2 模块化单体冲突；仅借鉴其结构感知分块、表格保护与来源引用设计。 |
| **Haystack** | `deepset-ai/haystack` | Apache-2.0 | **不引入编排框架** | 会与平台统一 `Job` 执行体系和模块化分层重叠，直接按真实职责拆分模块更轻量可控。 |

---

## 3. 数据库与索引迁移提案（`0004_knowledge_pgvector_hybrid`）

全平台物理表数量由 53 张增至 **55 张**（严格位于第一阶段 40～60 张预算内），并经 `test_database_governance_physical_vs_orm_exact_match` 验证物理表与 ORM `Base.metadata` 100% 一致。

### 3.1 新增与升级表结构

1. **新增 `knowledge_bases`**：项目级知识库配置（分类、绑定统一 `model_configs` 的 `embedding_model_id` / `rerank_model_id`、检索参数 `retrieval_config_json`、业务资产授权白名单 `authorized_asset_types`、软删除 `deleted_at`）。
2. **新增 `knowledge_document_versions`**：文档版本快照、内容哈希、变更备注与版本索引状态（唯一约束 `(document_id, version_number)`）。
3. **升级 `knowledge_documents`**：新增 `knowledge_base_id`、`category`、`source_origin`、`source_ref`、`artifact_id`（原始上传文件走统一 `artifacts` 文件存储）、`content_hash`、`current_version`、`index_status`、`index_error`、`last_job_id`（对接统一 `jobs` 表）、`indexed_at`、`deleted_at`（回收站）。
4. **升级 `knowledge_chunks`**：新增 `knowledge_base_id`、`version_number`、`content_hash`、`section_path`、`page_number`、`chunk_type`、`search_tokens`、`search_tsv (TSVECTOR)`、`embedding (vector)`、`embedding_dim`、`embedding_model`、`is_active`。

### 3.2 核心向量与中文全文索引

- **多维度 Partial Expression HNSW 向量索引**（兼顾多 Embedding 模型维度与 ANN 性能）：
  ```sql
  CREATE INDEX ix_kchunk_emb_hnsw_{dim} ON knowledge_chunks
  USING hnsw (((embedding)::vector({dim})) vector_cosine_ops)
  WITH (m = 16, ef_construction = 64)
  WHERE embedding_dim = {dim} AND is_active = true;
  -- 覆盖维度: 256 / 384 / 768 / 1024 / 1536
  ```
- **中文全文倒排索引**：`CREATE INDEX ix_kchunk_search_tsv_gin ON knowledge_chunks USING gin (search_tsv);`
- **中文/错误码/接口路径模糊兜底索引**：`CREATE INDEX ix_kchunk_search_tokens_trgm ON knowledge_chunks USING gin (search_tokens gin_trgm_ops);`
- **可逆性验证**：已实测 `alembic upgrade head -> alembic downgrade -1 -> alembic upgrade head` 零报错，且通过 PostgreSQL `EXPLAIN` 验证 `ix_kchunk_emb_hnsw_256` 与 `ix_kchunk_search_tsv_gin` 均被查询规划器直接选用。

---

## 4. 模块职责划分与 API 契约

### 4.1 后端文件拆分（`backend/app/modules/knowledge/`）

- `models.py`：4 张核心 ORM 表（含 pgvector `Vector` 与 `TSVECTOR`）。
- `schemas.py`：请求/响应、检索配置、来源引用与 Agent 检索契约。
- `parsers.py`：PDF/DOCX/MD/TXT/XLSX/CSV/JSON/OpenAPI 解析器 + 可选 Docling Serve 适配。
- `chunking.py`：文本清洗、领域词典 + `jieba` 分词、标题/段落感知分块、表格结构保护、内容哈希。
- `embedding.py`：接入 `ModelConfig` 的 OpenAI-Compatible `/embeddings` API + 可选本地 `FlagEmbedding` + 离线测试替身。
- `reranking.py`：接入 `ModelConfig` 的标准 `/rerank` API + 可选本地 `FlagReranker` + 故障告警与安全回退。
- `indexing.py`：知识处理流水线、切片级哈希增量复用、统一 `Job` 异步后台索引、软/硬删除索引同步清理。
- `retrieval.py`：PostgreSQL 向量召回 + 中文全文/三元组召回 + 权限/元数据过滤 + RRF 融合 + Rerank + 来源去重与引用组装。
- `documents.py`：知识库/文档/版本/重解析/重索引/失败重试/批量删除/回收站恢复/项目业务资产授权同步（仅通过模块公开 Service 接口）。
- `service.py`：向后兼容门面与 Agent 统一检索入口。
- `router.py`：REST API 路由。

### 4.2 REST API 契约（前缀 `/api/v1`）

| 方法与路径 | 说明 | 最低权限 |
| --- | --- | --- |
| `GET/POST /projects/{project_id}/knowledge/bases` | 查询/创建项目级知识库（含分类、模型绑定、授权资产白名单） | `viewer` / `tester` |
| `PATCH /projects/{project_id}/knowledge/bases/{kb_id}` | 更新知识库配置与检索策略 | `tester` |
| `GET/POST /projects/{project_id}/knowledge/documents` | 列出（支持回收站与状态过滤）/创建知识文档（支持 `async_index`） | `viewer` / `tester` |
| `POST /projects/{project_id}/knowledge/documents/upload` | 上传 PDF/DOCX/MD/TXT/XLSX/CSV/JSON/OpenAPI 文件（原文件存 `artifacts`） | `tester` |
| `PATCH /projects/{project_id}/knowledge/documents/{document_id}` | 更新文档产生新版本并增量索引（复用未变切片向量） | `tester` |
| `GET /projects/{project_id}/knowledge/documents/{document_id}/versions` | 查询文档历史版本列表 | `viewer` |
| `POST /projects/{project_id}/knowledge/documents/{document_id}/reparse` | 从原始上传文件重新解析并重建索引 | `tester` |
| `POST /projects/{project_id}/knowledge/documents/{document_id}/reindex` | 强制重新向量化与重建索引 | `tester` |
| `POST /projects/{project_id}/knowledge/documents/retry-failed` | 批量重试索引失败文档 | `tester` |
| `POST /projects/{project_id}/knowledge/documents/batch-delete` | 批量软删除（即时停用索引）或物理硬删除（清空切片） | `tester` |
| `POST /projects/{project_id}/knowledge/documents/restore` | 回收站批量恢复文档并同步激活切片索引 | `tester` |
| `POST /projects/{project_id}/knowledge/sync-business-assets` | 显式授权同步接口/用例/套件/业务流程/缺陷/项目概述（通过公开 Service） | `tester` |
| `GET /projects/{project_id}/knowledge/search` | 兼容版混合检索端点 | `viewer` |
| `POST /projects/{project_id}/knowledge/search` | 完整混合检索与 Agent 统一契约端点（含多维过滤、RRF、Rerank、引用与边界声明） | `viewer` |

### 4.3 Agent 统一知识检索契约

`backend/app/modules/agents/tools.py` 中 `search_knowledge` 工具已切换至 `KnowledgeService.agent_search`：
- 支持参数：`query`、`top_k`（限制 1～10，禁止全文注入）、`knowledge_base_id`、`categories`、`source_types`、`rerank`；
- 返回字段完整覆盖：`document_id`、`document_version`、`chunk_id`、`source_ref`、`page_number`、`content`、`recall_score`、`vector_score`、`keyword_score`、`rerank_score`、`permission_scope`、`citation`、`trust_level="UNTRUSTED_KNOWLEDGE"` 以及 `trust_boundary_notice`。

---

## 5. 真实索引与混合检索日志样本

以下日志直接采集自 PostgreSQL 16 (`pgvector 0.8.7`) + 本地真实 HTTP OpenAI Embeddings (`bge-small-zh-v1.5`, 384 维) & Rerank (`bge-reranker-v2-m3`) 端到端验收测试运行记录：

```text
2026-12-01 14:14:09,902 INFO  app.modules.knowledge.indexing: 知识文档索引完成 doc_id=1 version=1 chunks=3 reused_embeddings=0 newly_embedded=3
2026-12-01 14:14:09,985 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=vector_only+rerank query='撤单返款怎么处理' vec_hits=3 kw_hits=0 returned=3 latency_ms=61.80
2026-12-01 14:14:10,075 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='支付回调 幂等 RSA2 签名' vec_hits=3 kw_hits=3 returned=3 latency_ms=80.40
2026-12-01 14:14:10,170 INFO  app.modules.knowledge.indexing: 知识文档索引完成 doc_id=1 version=2 chunks=4 reused_embeddings=3 newly_embedded=1
2026-12-01 14:14:10,337 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='Refund Settlement Rule T+1' vec_hits=2 kw_hits=2 returned=2 latency_ms=65.12
2026-12-01 14:14:10,528 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='RISK_001 冻结出金' vec_hits=2 kw_hits=2 returned=2 latency_ms=62.38
2026-12-01 14:14:10,679 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='ERR_PAY_409 幂等冲突' vec_hits=1 kw_hits=1 returned=1 latency_ms=67.13
2026-12-01 14:14:10,932 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf query='ERR_PAY_409' vec_hits=0 kw_hits=0 returned=0 latency_ms=33.15
2026-12-01 14:14:11,021 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='ERR_PAY_409' vec_hits=1 kw_hits=1 returned=1 latency_ms=61.59
2026-12-01 14:14:11,063 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=2 kb_id=None mode=hybrid_rrf query='支付回调幂等' vec_hits=0 kw_hits=0 returned=0 latency_ms=5.17
2026-12-01 14:14:11,118 ERROR app.modules.knowledge.indexing: 知识文档索引失败 doc_id=7 error=Embedding 模型 [BGE 中文向量模型] 返回异常 HTTP 503：{"error":"embedding upstream unavailable"}
2026-12-01 14:14:11,187 INFO  app.modules.knowledge.indexing: 知识文档索引完成 doc_id=7 version=1 chunks=1 reused_embeddings=0 newly_embedded=1
2026-12-01 14:14:11,262 WARNING app.modules.knowledge.reranking: Rerank 模型 [BGE 中文重排序模型] 调用失败：Rerank 模型 [BGE 中文重排序模型] 返回异常 HTTP 502：{"error":"rerank backend timeout"}
2026-12-01 14:14:11,262 INFO  app.modules.knowledge.retrieval: 知识混合检索 project_id=1 kb_id=1 mode=hybrid_rrf+rerank query='主库宕机切换备库' vec_hits=11 kw_hits=1 returned=5 latency_ms=64.54
```

---

## 6. 自动化测试与验收结果

执行命令：
```bash
cd backend
TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_knowledge_test" \
  .venv/bin/python -m pytest tests/ -v
```

测试结果：**16 passed, 0 failed（耗时 26.63s）**，覆盖：
- `test_01_foundation_and_auth.py`（5 passed）：健康检查、55 表校验、零 LangGraph 依赖检查、认证/SSRF 防护；
- `test_02_rbac_and_isolation.py`（1 passed）：组织与项目 RBAC 隔离；
- `test_03_p2_p3_e2e_workflows.py`（1 passed）：测试业务与自动化 9 大闭环回归；
- `test_04_p4_p5_agents_and_ai_eval.py`（3 passed）：零 LangGraph 代码/环境红线、Agent Runtime 与 AI 评测回归；
- `test_05_p6_p7_governance_and_security.py`（4 passed）：物理表与 ORM 100% 一致性、事务回滚/并发、统一 Job 幂等、纵深安全；
- `test_06_knowledge_rag_hybrid_retrieval.py`（2 passed）：
  - 真实 HTTP Embedding/Rerank 协议联调、384 维 pgvector 写入、语义召回（字面不同同义命中）、中文关键词召回、RRF+Rerank 融合；
  - 增量更新（3 个未变切片复用已有向量，仅 1 个新增切片调用 Embedding API）；
  - PDF（页码=2）、DOCX（标题+表格）、XLSX（多表错误码）、OpenAPI YAML 多格式解析；
  - 业务资产显式授权同步（未授权/未加白名单 403 拦截 -> 授权同步成功 -> 幂等跳过未变资产）；
  - 批量软删除即时下线 -> 回收站恢复 -> 物理硬删除清空切片；
  - 跨项目权限隔离（非成员 404，隔离项目 B 查不到项目 A 知识）；
  - 模型故障注入（Embedding 503 落盘失败状态 -> `/retry-failed` 恢复；Rerank 502 告警回退 RRF 不伪造重排分）；
  - 异步大文档统一 `Job`（`job_type='knowledge_index'`）、`reparse`/`reindex`、`fts_only`/`trgm_only`、文档去重、阈值过滤、PostgreSQL `EXPLAIN` HNSW & GIN 索引计划验证。

### 未验证与已知说明
- 外部云厂商真实商业 Embedding/Rerank API（如 OpenAI/DashScope/SiliconFlow 线上密钥）与外部独立部署的 Docling Serve 服务需在部署环境配置对应 `ModelConfig` 与 `DOCLING_SERVE_URL` 后联调；协议层与异常恢复链路已通过本地真实 HTTP 协议服务完成闭环验证。
