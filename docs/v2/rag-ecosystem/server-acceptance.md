# 服务器端真实模型与外部服务验收手册（Server Acceptance Runbook）

> **当前状态**：`BLOCKED / EXTERNAL VALIDATION PENDING`（本地开发机未注入真实云厂商/内网推理服务 API Key 与服务器域名）  
> **适用时机**：由运维或项目负责人提供已授权的 Embedding / Rerank（及可选 Docling Serve / Langfuse）端点与凭据后，按本手册逐步在目标服务器执行实测验收。

---

## 1. 升级前准备与数据备份（必做）

1. **数据库全量快照备份**（严禁触碰旧生产库，仅操作当前 V2 目标库）：
   ```bash
   pg_dump -Fc --no-owner --no-privileges "$DATABASE_URL" -f "backup_pre_rag_$(date +%Y%m%d_%H%M%S).dump"
   ```
2. **核对出站白名单与安全环境变量**（禁止将 API Key 写入代码、日志或截图）：
   - `OUTBOUND_ALLOWED_HOSTS`：仅配置已批准的推理网关域名/内网服务主机（如 `api.siliconflow.cn,dashscope.aliyuncs.com,tei.internal,docling.internal`）；
   - `DOCLING_SERVE_URL`（可选）：指向已固定版本（`v1.40.x`）的独立 Docling Serve 容器地址；
   - `OBSERVABILITY_ALLOW_RAW_CONTENT=false`（默认保持 `false`，禁止将原始知识正文外发至外部 Langfuse）。
3. **部署镜像与执行迁移**：
   ```bash
   cd backend
   alembic heads            # 确认单一 head: add_rag_ecosystem_cols
   alembic upgrade head
   ```
4. **重启 `backend`、`rq-worker` 与 `frontend` 容器**，确认 `rq-worker` 启动日志打印：
   `RQ Worker 已注册任务执行器类型: ['knowledge_index', 'knowledge_rebuild', 'pipeline']`。

---

## 2. 真实模型注册与能力探针验收

1. 登录系统管理后台 `/admin/models`（或通过 API `POST /api/v1/organizations/{org_id}/models`）：
   - 注册真实 **Embedding 模型**（如 `BAAI/bge-m3`，`model_kind="embedding"`，`provider="openai_compatible"` 或 `"tei"`）；
   - 注册真实 **Rerank 模型**（如 `BAAI/bge-reranker-v2-m3`，`model_kind="rerank"`，`provider="openai_compatible"` 或 `"tei"`）。
2. 点击 **探测**（`POST /api/v1/organizations/{org_id}/models/{id}/test`），逐项核查并记录：
   - [ ] 返回 `ok: true`，无明文密钥回显；
   - [ ] Embedding 探针返回真实 `protocol`、`dimension`（如 `1024`）、`fingerprint`、`latency_ms` 及脱敏 `request_id`；
   - [ ] Rerank 探针返回真实 `protocol`、`returned_count=2`、`semantic_order_ok=true`、`latency_ms` 及 `request_id`；
   - [ ] 在供应商后台核对对应 `request_id` 的真实调用账单/请求日志。

---

## 3. 小库灰度验证 -> 受控全量重建

1. **小库灰度（Canary KB）**：
   - 选取或新建 1 个仅含 3~5 篇真实业务文档（含 PDF 表格、DOCX 标题、OpenAPI 契约、XLSX 错误码）的小型知识库；
   - 在 `/workspace/knowledge` →「知识库配置」中选择已授权 Embedding & Rerank 模型，点击 **测试 Embedding** / **测试 Rerank** 验证免密钥在线探测；
   - 保存配置并点击 **预览并执行安全代际重建**，确认弹窗显示正确影响文档数与代际号（`v1 → v2`）后提交；
   - 在「执行记录」确认 `knowledge_rebuild` Job 由 `rq-worker` 消费并成功结束；
   - 核查「模型生效态与索引覆盖健康度」：`vector_coverage_ratio = 100%`、`active_index_generation = 2`、`rebuild_required = false`。
2. **真实检索与 Agent 引用验证**：
   - 在「检索诊断与策略对比」分别执行精确错误码、中文同义改写查询，并开启「双策略对比（Hybrid+Rerank vs 仅关键词）」；
   - 确认返回真实 `stage_timings_ms`、`rerank_status="succeeded"`、正确页码/章节引用与原文匹配；
   - 在 SuperAgent 对话工作台发起 1 次依赖该知识库规则的测试点生成任务，确认 Worker 产物包含真实 `document_id`、`chunk_id` 与 `citation_label`，且 `tool.completed` 事件记录了检索模式与耗时。
3. **受控全量重建（Bulk Rebuild）**：
   - 确认灰度库延迟、供应商限流配额（RPM/TPM）与服务器 CPU/内存/PostgreSQL 连接数稳定后，分批对存量知识库执行 `rebuild-preview` → 确认重建（`batch_size=10`）。

---

## 4. 服务器验收签字表（待实测填写）

| 验收项 | 目标证据 | 状态 | 实测记录（由部署执行人填写） |
| --- | --- | --- | --- |
| 数据库备份与 `alembic upgrade head` | 备份文件 SHA-256 + 零报错迁移日志 | `NOT TESTED` | — |
| 真实 Embedding 探针与调用 | 供应商 `request_id` + 维度 + 延迟 | `BLOCKED` | 等待服务器凭据 |
| 真实 Rerank 探针与调用 | 供应商 `request_id` + `semantic_order_ok` | `BLOCKED` | 等待服务器凭据 |
| 可选 Docling Serve PDF/DOCX 转换 | `parser_used="docling_serve"` + `doc_item_refs` | `BLOCKED` | 等待 Docling Serve 实例 |
| 小库灰度重建与 100% 向量覆盖 | `knowledge_rebuild` Job 成功 + 覆盖率 100% | `BLOCKED` | 等待服务器凭据 |
| 36 条基准真实模型复测 | 真实 Recall@5 / MRR@5 / nDCG@5 / 成本 | `BLOCKED` | 等待服务器凭据 |
| 生产/预发资源水位观测 | API/RQ 内存、PG CPU 与 HNSW 查询耗时 | `NOT TESTED` | — |
