# Knowledge Center 数据库迁移、兼容验证与安全回滚方案（KC12 / 13.1）

> **适用版本**：`feature/knowledge-center`（基线 `dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）  
> **Alembic 变更链**：`pipeline_attempt_history` -> `add_knowledge_center_tables`（27 字符，满足 `VARCHAR(32)` 约束，单一 head）  
> **变更性质**：纯增量、非破坏性 DDL（仅新增 2 列 + 2 张表，不修改/不删除任何存量 RAG 表结构与数据）

---

## 1. 变更范围与零破坏承诺

1. **`knowledge_bases` 增量列（向后兼容）**：
   - `summary_model_id INTEGER NULL REFERENCES model_configs(id) ON DELETE SET NULL`
   - `summary_config_json JSONB NOT NULL DEFAULT '{}'::jsonb`（默认关闭自动摘要 `auto_summarize=false`）
2. **新增表（与存量四表解耦）**：
   - `knowledge_sections`：文档内容版本绑定的确定性章节阅读投影与规范化原文块。
   - `knowledge_summaries`：不可变摘要修订（`section | document | topic | base`），生成态与审核态正交。
3. **存量 4 张核心 RAG 表完全保留**：
   - `knowledge_bases`、`knowledge_documents`、`knowledge_document_versions`、`knowledge_chunks` 的列定义、向量/FTS/Trigram 索引与检索流水线不做破坏性修改。
   - 严禁将摘要写回 `knowledge_chunks`，严禁在迁移期间自动触发向量重建或外部 LLM 调用。

---

## 2. 发布前强制备份（严禁跳过）

在任何变更前，必须完成逻辑备份并验证备份文件可读性（严禁直接连接生产库执行测试或开发脚本）：

```sh
# 1. 记录当前版本与时间戳
export KC_RELEASE_TS=$(date +%Y%m%d_%H%M%S)
export KC_BACKUP_FILE="/var/backups/atp/atp_pre_kc_${KC_RELEASE_TS}.dump"

# 2. PostgreSQL 自定义格式逻辑备份（不锁业务读）
pg_dump -Fc --no-owner --no-acl -d "${PROD_DATABASE_URL}" -f "${KC_BACKUP_FILE}"

# 3. 校验备份归档完整性与对象清单
pg_restore -l "${KC_BACKUP_FILE}" > "${KC_BACKUP_FILE}.toc"
sha256sum "${KC_BACKUP_FILE}" > "${KC_BACKUP_FILE}.sha256"
```

同时备份当前运行的应用镜像标签、环境变量模板（脱敏存档）及对象存储/制品目录快照策略确认单。

---

## 3. 一次性克隆库（Disposable Clone）预演升级

正式窗口前，必须在与生产同版本 PostgreSQL 16（含 `pgvector`、`pg_trgm`）的隔离一次性克隆库完成全流程预演：

```sh
# 1. 创建隔离克隆库并恢复生产备份
createdb -h "${CLONE_HOST}" -U "${CLONE_USER}" "atp_kc_dryrun_${KC_RELEASE_TS}"
pg_restore --no-owner --no-acl -d "${CLONE_DATABASE_URL}" "${KC_BACKUP_FILE}"

# 2. 记录升级前存量数据与索引指纹（见第 4 节 SQL）
psql "${CLONE_DATABASE_URL}" -f /tmp/kc_fingerprint_check.sql > /tmp/kc_fp_before.txt

# 3. 执行 Alembic 增量升级
cd backend
DATABASE_URL="${CLONE_DATABASE_URL}" .venv/bin/python -m alembic upgrade add_knowledge_center_tables

# 4. 校验单一 head 与版本号
DATABASE_URL="${CLONE_DATABASE_URL}" .venv/bin/python -m alembic current
psql "${CLONE_DATABASE_URL}" -c "SELECT version_num, length(version_num) FROM alembic_version;"

# 5. 对比升级后存量指纹
psql "${CLONE_DATABASE_URL}" -f /tmp/kc_fingerprint_check.sql > /tmp/kc_fp_after.txt
diff -u /tmp/kc_fp_before.txt /tmp/kc_fp_after.txt
```

预演完成后销毁一次性克隆库（`dropdb`），避免残留敏感测试副本。

---

## 4. 存量数据与索引指纹基线核验

升级前后必须执行以下只读 SQL 核对，确认存量四表行数、内容哈希与向量索引代际 100% 一致：

```sql
-- 1. 四张存量 RAG 表行数与内容哈希指纹
SELECT 'knowledge_bases' AS tbl, count(*) AS cnt,
       md5(coalesce(string_agg(id::text || ':' || active_index_generation::text || ':' || active_embedding_fingerprint, ',' ORDER BY id), '')) AS fp
FROM knowledge_bases
UNION ALL
SELECT 'knowledge_documents', count(*),
       md5(coalesce(string_agg(id::text || ':' || current_version::text || ':' || content_hash || ':' || index_status, ',' ORDER BY id), ''))
FROM knowledge_documents
UNION ALL
SELECT 'knowledge_document_versions', count(*),
       md5(coalesce(string_agg(id::text || ':' || document_id::text || ':' || version_number::text || ':' || content_hash, ',' ORDER BY id), ''))
FROM knowledge_document_versions
UNION ALL
SELECT 'knowledge_chunks', count(*),
       md5(coalesce(string_agg(id::text || ':' || index_generation::text || ':' || embedding_fingerprint || ':' || is_active::text, ',' ORDER BY id), ''))
FROM knowledge_chunks;

-- 2. 校验存量知识库摘要配置默认值（升级后必须全部默认关闭）
SELECT count(*) AS legacy_kb_total,
       count(*) FILTER (WHERE summary_model_id IS NOT NULL) AS bound_summary_model_cnt,
       count(*) FILTER (WHERE coalesce((summary_config_json->>'auto_summarize')::boolean, false)) AS auto_summarize_enabled_cnt
FROM knowledge_bases;
```

**通过标准**：
- 升级前后四张表 `cnt` 与 `fp` 逐行完全一致（`diff` 为空）；
- 升级后 `bound_summary_model_cnt = 0` 且 `auto_summarize_enabled_cnt = 0`；
- 存量关键词/混合检索接口（`/api/v1/projects/{project_id}/knowledge/search`）回归结果无退化。

---

## 5. 功能开关与自动摘要默认关闭策略

1. **数据库与 Schema 默认关闭**：
   - `knowledge_bases.summary_config_json` 默认值为 `{}`，对应 `SummaryConfig.auto_summarize = False`。
   - `knowledge_bases.summary_model_id` 默认为 `NULL`，且仅允许绑定 `model_kind = 'chat'` 的启用态组织模型。
2. **零静默外呼原则**：
   - 升级完成后，即使集群已部署新版本，也不会对存量文档自动发起摘要生成任务，不会产生未授权的外部 LLM Token 消耗。
3. **分阶段灰度开启**：
   - 阶段 A（只读验证）：仅开放目录分页、三栏原文阅读器、版本对比与证据锚点能力；不开启自动摘要。
   - 阶段 B（单项目试点）：由项目 `tester`/`admin` 为单个试点知识库显式绑定 `chat` 模型并执行单篇/小批量（默认上限 <= 20 篇）摘要预览与手动触发。
   - 阶段 C（按需推广）：确认成本、延迟与审核流稳定后，按知识库粒度决定是否开启自动摘要。

---

## 6. 阅读投影懒加载与分批回填策略（Lazy / Batched Projection Backfill）

为避免升级瞬间对存量海量文档集中解析导致数据库连接池或 CPU 抖动，采用“按需懒加载 + 受控分批回填”双轨策略：

1. **懒加载（Lazy Projection）**：
   - 用户首次打开某文档阅读器（`/documents/{id}/sections` 或 `/documents/{id}/content`）时，若当前 `(document_id, current_version)` 尚无活跃 `knowledge_sections`，按需生成并原子落库，直接返回可读章节。
2. **受控分批回填（Batched Backfill）**：
   - 存量历史文档可通过 `knowledge_projection` 任务入队至独立后台队列 `atp_background`（与 `atp_agent`、`atp_pipeline` 隔离），按项目/知识库分批、限并发执行。
   - 每批建议 <= 50 篇，观察宿主机 CPU、PostgreSQL IO 及 `atp_background` 积压长度后再推进下一批。
3. **投影与向量索引解耦**：
   - 纯向量索引重建（`knowledge_rebuild`）仅刷新 `knowledge_chunks` 向量代际，**绝不**清空或使既有 `knowledge_sections` 失效；仅当文档内容版本变更或解析器/投影指纹变化时，原子切换 `is_active` 与 `retired_at`。

---

## 7. 安全回滚预案（严禁生产自动删表）

> **红线声明**：生产环境发生异常需要回退时，**严禁自动执行 `alembic downgrade -1`**。`downgrade()` 包含 `DROP TABLE knowledge_summaries`、`DROP TABLE knowledge_sections` 及 `DROP COLUMN`，在生产环境执行将造成不可逆数据丢失。

### 7.1 优先方案：零数据丢失的应用层快速回滚（RTO < 5 分钟）

1. **停止增量写入与外呼**：
   - 将试点知识库 `summary_config_json` 中 `auto_summarize` 置为 `false`（或暂停 `knowledge_summary` / `knowledge_projection` 入队）。
   - 等待 `atp_background` 中正在执行的摘要/投影任务自然结束或安全取消。
2. **回退应用与 Worker 镜像**：
   - 将后端 API、前端静态资源与 RQ Worker 镜像回退至基线提交 `dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`。
3. **兼容性保证**：
   - 旧版应用仅读写存量 4 张 RAG 表；`knowledge_bases` 新增列 `summary_model_id` 允许为空、`summary_config_json` 带服务端默认 `'{}'::jsonb`，旧版 `INSERT`/`UPDATE` 语句无需改动即可正常运行。
   - `knowledge_sections` 与 `knowledge_summaries` 作为只读留存表保留在库中，完整保留已审核摘要与审计证据。

### 7.2 仅限演练库或经 DBA 书面审批后的结构清理

仅当明确满足以下全部条件时，方可考虑执行结构降级：
1. 已确认属于一次性演练库，或已获得 DBA 与业务负责人双重书面审批；
2. 已导出 `knowledge_sections` 与 `knowledge_summaries` 全量备份并校验 SHA-256；
3. 应用已全部切回旧版并确认无活跃会话引用增量表。

满足上述条件后，由 DBA 在变更窗口内人工执行：

```sh
cd backend
DATABASE_URL="${TARGET_DATABASE_URL}" .venv/bin/python -m alembic downgrade pipeline_attempt_history
```
