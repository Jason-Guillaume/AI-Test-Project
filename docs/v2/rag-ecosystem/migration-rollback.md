# 数据库迁移与安全回滚方案（`add_rag_ecosystem_cols`）

> **迁移文件**：[add_rag_ecosystem_indexing_fields.py](../../../backend/alembic/versions/add_rag_ecosystem_indexing_fields.py)  
> **Revision ID**：`add_rag_ecosystem_cols`  
> **Down Revision**：`add_superagent_reliability_cols`  
> **新增物理表数量**：`0`（复用既有 `knowledge_bases`、`knowledge_documents`、`knowledge_chunks`）

---

## 1. Schema 变更明细（全量向后兼容、带 `server_default`）

| 目标表 | 新增列 / 索引 | 类型与默认值 | 业务语义 |
| --- | --- | --- | --- |
| `knowledge_bases` | `active_index_generation` | `INTEGER NOT NULL DEFAULT 1` | 当前对外提供检索的活跃索引代际号 |
| `knowledge_bases` | `active_embedding_fingerprint` | `VARCHAR(128) NOT NULL DEFAULT ''` | 活跃代际冻结的 Embedding 模型配置指纹 |
| `knowledge_bases` | `active_embedding_dim` | `INTEGER NULL` | 活跃代际冻结的向量维度 |
| `knowledge_bases` | `active_embedding_model` | `VARCHAR(160) NOT NULL DEFAULT ''` | 活跃代际冻结的模型标识 |
| `knowledge_bases` | `active_embedding_model_id` | `INTEGER NULL FK -> model_configs.id (SET NULL)` | 活跃代际冻结的模型配置主键 |
| `knowledge_bases` | `rebuild_required` / `rebuild_reason` | `BOOLEAN NOT NULL DEFAULT false` / `VARCHAR(255) NOT NULL DEFAULT ''` | 模型或分块策略变更后的待重建标记与原因 |
| `knowledge_bases` | `chunking_config_json` | `JSONB NOT NULL DEFAULT '{}'::jsonb` | 分块策略（Docling Hybrid / 结构感知、单位、上限、最大 Token） |
| `knowledge_documents` | `parse_status` / `keyword_status` / `vector_status` | `VARCHAR(24) NOT NULL DEFAULT 'pending'` | 解析、关键词倒排与向量索引三态分离追踪 |
| `knowledge_documents` | `parser_used` / `chunker_used` | `VARCHAR(64) NOT NULL DEFAULT ''` | 实际生效的解析器与分块器名称 |
| `knowledge_documents` | `index_generation` / `embedding_fingerprint` / `vector_chunk_count` | `INTEGER DEFAULT 1` / `VARCHAR(128) DEFAULT ''` / `INTEGER DEFAULT 0` | 文档当前所处索引代际、向量指纹与有效向量切片数 |
| `knowledge_chunks` | `index_generation` / `embedding_fingerprint` / `doc_item_refs` | `INTEGER DEFAULT 1` / `VARCHAR(128) DEFAULT ''` / `JSONB DEFAULT '[]'::jsonb` | 切片代际、指纹隔离列与 Docling 节点溯源引用 |
| `knowledge_chunks` | `ix_kchunk_project_gen_fp` + 单列索引 | B-Tree 复合索引 `(project_id, knowledge_base_id, index_generation, embedding_fingerprint, is_active)` | 支撑多库代际与指纹过滤低开销召回 |

---

## 2. 迁移执行与往返验证

1. **升级命令**：
   ```bash
   cd backend
   alembic heads          # 确认单一 head: add_rag_ecosystem_cols
   alembic upgrade head
   ```
2. **存量数据平滑兼容**：
   - 既有已索引文档默认 `index_generation = 1`、`embedding_fingerprint = ''`、`vector_status = 'pending'`；
   - 绑定真实 Embedding 模型后，通过知识库「健康度诊断」可自动识别全部存量无向量文档（`keyword_only_documents`），经影响预览确认后触发代际重建（`v1 -> v2`）完成无停机回填。

---

## 3. 应用与数据库回滚预案

### 3.1 索引代际级回滚（在线零中断，无需停库）
- 重建失败或用户取消时，Worker 自动调用 `_cleanup_staging_generation` 删除未发布的 `next_generation`（`is_active=False`）切片；
- `knowledge_bases.active_index_generation` 与旧代际活跃切片全程未被修改，线上检索不中断。

### 3.2 代码与 Schema 完整回滚步骤
1. 停止新版本后端 API 与 `rq-worker` 进程，避免写入新列。
2. 执行数据库降级至基线迁移：
   ```bash
   cd backend
   alembic downgrade add_superagent_reliability_cols
   ```
3. 切回 `rebuild/v2 @ 766f9b0` 镜像并重启后端、前端与 `rq-worker`。
4. 若降级前已产生备份（推荐升级前 `pg_dump -Fc`），可在极端异常时通过 `pg_restore` 完整恢复至升级前快照。

> **本地实测结果**：已通过 `scripts/quality_gate.py` 第 9 项（空库初始化 -> `alembic heads` 单头检查 -> `upgrade head` -> `downgrade -1` -> `upgrade head`）全流程验证。
