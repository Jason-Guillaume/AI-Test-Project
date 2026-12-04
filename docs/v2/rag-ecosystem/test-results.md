# RAG 生态集成测试与验证证据汇总

> **特性分支**：`feature/rag-ecosystem-integration`（基于 `rebuild/v2 @ 766f9b0`）  
> **状态图例**：`PASS`（已实测通过） / `FAIL`（失败） / `BLOCKED`（因缺少外部服务凭据或独立实例阻塞） / `NOT TESTED`（尚未执行）

---

## 1. 本地门禁与专项验收总览

| 门禁维度 | 测试项与命令 | 结果 | 实证摘要 |
| --- | --- | --- | --- |
| **真实外部服务集成** | 线上商业/自建 Embedding、Rerank、Docling Serve、Langfuse 真实端点冒烟 | `BLOCKED` | 本地环境未注入外部服务凭据与独立部署地址；详见 `server-acceptance.md` |
| **协议合约与安全拦截（本地 HTTP 控桩）** | `pytest tests/test_rag_model_binding_and_probing.py` | `PASS` | OpenAI `/embeddings` + TEI `/embed` & `/rerank` 实测探针、401/429/维度异常/非法下标、`model_kind` 隔离、跨组织 404、SSRF 拦截、未配置默认 `keyword_only`、非测试环境禁 `test_double` |
| **解析、分块与代际安全重建** | `pytest tests/test_rag_docling_chunking_and_rebuild.py` | `PASS` | Docling Serve `/v1/chunk/hybrid/file` 溯源保留与宕机回退、OpenAPI `requestBody` 保护、XLSX 表头、含前缀 Token 硬上限（<=96）、未确认拦截、`v1->v2` 向量回填、`v2->v3` 故障回滚保留旧索引在线 |
| **检索回归、异构分组与 Agent 集成** | `pytest tests/test_rag_retrieval_regressions_and_agent.py` | `PASS` | 同维异模型 `fingerprint_mismatch` 零混用、多库异构单次查询向量化、部分/畸形重排（`degrade` vs `strict`）、陈旧版本剔除、跨项目隔离、KB 策略继承、`TraceRecorder` 原文与密钥脱敏 |
| **既有知识库与异步 Job 回归** | `pytest tests/test_knowledge_documents.py tests/test_knowledge_hybrid_retrieval.py` | `PASS` | 持久化 `knowledge_index` Job、reparse/reindex、PG `EXPLAIN` 验证 HNSW 256d 与 GIN `TSVECTOR` 索引命中 |
| **36 条中文领域检索质量基准（控桩）** | `backend/.venv/bin/python scripts/run_rag_quality_benchmark.py` | `PASS`（仅本地控桩） | `hybrid_rrf` Recall@5=`1.0000`（P50 `39.52ms`），详见 `retrieval-quality.md`；真实外部模型基准状态为 `BLOCKED` |
| **Playwright UI 与亮/暗双主题 E2E** | 真实 Chromium 驱动 `/admin/models`、`/workspace/knowledge`、`/workspace/ai/workbench/:taskId` | `PASS` | 10 张亮/暗双主题截图落盘 `docs/v2/rag-ecosystem/screenshots/`（配置、在线探针、分块预览、双策略对比、未配置降级态、Agent Worker 引用） |
| **全本地 10 项工程质量门禁** | `python3 scripts/quality_gate.py` | `PASS` | 10/10 全绿：Ruff + C901、Import Linter (3/3)、循环依赖 (15 后端模块 / 151 前端节点)、命名/行数/函数长度、OpenAPI 契约、前端 TS/ESLint/单测 (5/5) + Vite 生产构建、Alembic 单头升级/降级/再升级往返、全仓 pytest 116 passed（含 CI/Allure/飞书既有回归） |

---

## 2. Playwright 浏览器截图证据清单（`docs/v2/rag-ecosystem/screenshots/`）

| 截图文件 | 主题 | 验证内容 |
| --- | --- | --- |
| `models-center-light.png` / `models-center-dark.png` | 亮 / 暗 | 模型管理中心 `embedding`/`rerank` 类型标签、健康态与维度展示 |
| `kb-documents-light.png` | 亮 | 文档列表三态标签（解析/关键词/向量）、代际标记与批量维护操作栏 |
| `kb-settings-light.png` / `kb-settings-dark.png` | 亮 / 暗 | 模型生效态健康度、冻结指纹、免密钥在线探针成功提示、分块与折叠高级检索策略 |
| `kb-chunk-preview-light.png` | 亮 | 分块策略实时预览抽屉（预计切片数、最大 Token 上限与章节路径） |
| `kb-retrieval-compare-light.png` / `kb-retrieval-compare-dark.png` | 亮 / 暗 | 语义检索 `hybrid_rrf+rerank` vs `keyword_only` 双策略并排对比、真实分阶段耗时与评分拆解 |
| `kb-fallback-degraded-light.png` | 亮 | 未配置模型知识库显式降级提示（`embedding_model_not_configured`、`0%` 向量覆盖、`skipped_unconfigured`） |
| `agent-cited-worker-light.png` | 亮 | SuperAgent Worker 真实执行并保留知识库来源引用 |
