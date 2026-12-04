# RAG 开源生态复用矩阵与实证台账

> **基线提交**：`rebuild/v2 @ 766f9b0ab20027948b38281e24a513da58ce029a`  
> **特性分支**：`feature/rag-ecosystem-integration`  
> **日期**：2026-12-04  
> **核心原则**：严格区分「已安装依赖」「已实现适配器」「已配置外部服务」「实际运行已验证」四个状态，绝不将本地测试桩等同于线上真实推理验证。

---

## 1. 上游开源组件与模型权重台账

| 组件 / 模型 | 上游仓库 / 来源 | 固定版本 / 标签 | 代码 / 权重许可证 (SPDX) | 依赖形态 | 状态矩阵（安装 / 适配 / 配置 / 实测） | 选型与回退说明 |
| --- | --- | --- | --- | --- | --- | --- |
| **PostgreSQL + pgvector** | `pgvector/pgvector` | `0.8.0-pg16` (容器) | `PostgreSQL` | 数据库扩展 | 已安装 / 已适配 / 本地运行 / **PASS（实测）** | 复用主库 `knowledge_chunks`、多维局部 HNSW 索引与 `TSVECTOR`/`pg_trgm`，零新增向量库。 |
| **pgvector-python** | `pgvector/pgvector-python` | `0.5.1` (`requirements.txt`: `>=0.3.6,<1.0`) | `MIT` | Python SDK | 已安装 / 已适配 / 本地运行 / **PASS（实测）** | 官方 SQLAlchemy `Vector` 列映射；融合逻辑对齐 `examples/hybrid_search/rrf.py`。 |
| **jieba** | `fxsjy/jieba` | `0.42.1` (`>=0.42.1,<1.0`) | `MIT` | Python SDK | 已安装 / 已适配 / 本地运行 / **PASS（实测）** | 配合软件测试领域词典 + 下划线错误码完整保留，驱动 `to_tsvector('simple', ...)`。 |
| **tiktoken** | `openai/tiktoken` | `0.14.0` (已随环境安装) | `MIT` | Python SDK | 已安装 / 已适配 / 本地运行 / **PASS（实测）** | 用于精确计量切片 Token（含 `[section_path]` 前缀），强制防 Embedding 静默截断；未安装时有保守估算回退。 |
| **pypdf / python-docx / openpyxl / PyYAML** | PyPI 官方维护库 | `pypdf 6.21.4` / `python-docx 1.2.0` / `openpyxl 3.1.5` / `PyYAML 6.0.3` | `BSD-3-Clause` / `MIT` | Python SDK | 已安装 / 已适配 / 本地运行 / **PASS（实测）** | 保留 OpenAPI 契约（含 `requestBody` + `responses`）、Excel 多表头及 PDF/DOCX 轻量回退。 |
| **Docling / Docling Serve** | `docling-project/docling-serve` | v1 API (`v1.40.x` 协议对齐) | `MIT` | 独立 HTTP 服务适配 | 未在 API 容器安装 / 已适配 `/v1/chunk/hybrid/file` & `/v1/convert/file` / 外部未配置 / **合约实测 PASS，外部服务 BLOCKED** | 严禁在 API 容器引入 PyTorch/OCR 重型依赖；通过 `DOCLING_SERVE_URL` + `GuardedTransport` 接入，不可用时显式记录 `fallback_reason` 并回退内置结构感知解析器。 |
| **FlagEmbedding / BGE** | `FlagOpen/FlagEmbedding` | `BAAI/bge-m3` (`1024d`, 8192 tok) / `BAAI/bge-reranker-v2-m3` (8192 tok) | 代码 `MIT`；`bge-m3` 权重 `MIT`；`bge-reranker-v2-m3` 权重 `Apache-2.0` | 远程推理优先 + 可选动态加载 | 未在 API 容器安装 / 已适配 OpenAI `/embeddings`、标准 `/rerank` 及可选本地入口 / 外部凭据未提供 / **合约实测 PASS，线上服务 BLOCKED** | 默认通过统一 `ModelConfig` 调用远端兼容接口；正式环境禁用伪哈希向量，未配置即显式 `keyword_only`。 |
| **Hugging Face TEI** | `huggingface/text-embeddings-inference` | TEI v1 HTTP 协议 (`/embed`, `/rerank`) | `Apache-2.0` | 独立推理服务适配 | 独立候选服务 / 已适配 `provider="tei"` 原生请求与响应结构 / 外部未配置 / **合约实测 PASS，外部服务 BLOCKED** | 支持 `{"inputs", "truncate": true}` 与 `{"query", "texts", "truncate": true}` 原生协议差异，自动校验索引与有限浮点值。 |
| **Ant Design 5 / ProComponents** | `ant-design/ant-design` / `pro-components` | `antd 5.21.6` / `pro-components 2.8.10` | `MIT` | 前端依赖 | 已安装 / 已复用 / 本地运行 / **PASS（Playwright 亮暗双主题实测）** | 仅在既有 `KnowledgeBasePage` 与 `ModelsManagementPage` 上下文扩展，不建第二套知识台或新设计系统。 |
| **Langfuse** | `langfuse/langfuse` | `5.0.2` (`>=2.0.0,<6.0`) | `MIT` (SDK) | 可选观测 SDK | 已安装 / 已适配脱敏 Span / 外部未配置 / **脱敏单测 PASS，外部服务 BLOCKED** | 默认强制 `redact_sensitive_data` + 策略剥离正文/密钥字段，未配置凭据时安全 no-op。 |
| **RQ + Redis** | `rq/rq` + `redis:7.4-alpine` | `rq 3.0.1` / `redis 5.2+` | `BSD-2-Clause` | 统一队列底座 | 已安装 / 已注册 `knowledge_index` & `knowledge_rebuild` / 本地运行 / **PASS（实测）** | 替代进程内 `BackgroundTasks`，支持租约心跳、取消检测、并发锁与代际围栏。 |
| **RAGFlow / LlamaIndex / Haystack** | 仅作架构参考 | — | `Apache-2.0` / `MIT` | **不引入** | 不适用 | 严禁重复引入第二套向量存储、编排框架或 Agent 框架。 |

---

## 2. 传递依赖与合规核查

1. **零新增重型依赖**：本次实现未修改 `backend/requirements.txt` 与 `frontend/package.json`，API 容器保持零 PyTorch、零 Transformers、零 LangGraph、零 `jiwer`/`funasr`。
2. **许可证纯净性**：全部采用与适配组件均为 `MIT`、`Apache-2.0`、`BSD-2/3-Clause` 或 `PostgreSQL` 宽松许可；未复制任何 AGPL / GPL / Commons Clause 源码。
3. **PoC 实证边界**：
   - 本地已完成 PostgreSQL 16 + `pgvector 0.5.1` + GIN `TSVECTOR` + `pg_trgm`、本地 HTTP 双协议（OpenAI Compatible + TEI Native）探针与推理、本地 HTTP Docling Serve v1 `/v1/chunk/hybrid/file` 协议与不可达回退、RQ 持久化任务队列及 Playwright 双主题 UI 闭环 PoC；
   - 外部云厂商商业 Embedding/Rerank API、独立部署 Docling Serve 实例与线上 Langfuse 服务因未提供服务器凭据，严格标注为 **`BLOCKED / EXTERNAL VALIDATION PENDING`**。
