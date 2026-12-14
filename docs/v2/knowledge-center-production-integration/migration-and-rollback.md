# Knowledge Center V2 生产集成 — 迁移与回滚方案

> **测试实现 SHA**：`20029b3fb5e52cfad73bd202ef2fb089b6bd7212`

## 1. 数据库 Schema 与迁移影响评估

- **新增业务表**：**0 张**（全平台业务表总数严格维持 **103 张**不变）。
- **新增列 / 索引 / Alembic 迁移脚本**：**0 个**。本次生产路径集成全部复用现有已发布表结构与 JSONB/索引字段：
  - `jobs`: `parent_job_id`, `root_job_id`, `effective_config_json`, `usage_json`, `payload`, `result_summary`, `claim_token`, `attempt_no`, `lease_expires_at`, `cancel_requested`
  - `knowledge_summaries`: `source_manifest_json`（向后兼容 v1 与 v2 清单格式）, `input_manifest_hash`, `usage_json`, `coverage_processed`, `coverage_total`, `uq_ksum_one_current_per_scope`
  - `knowledge_documents`: `metadata_json["auto_summary_intent"]`（轻量原子意图与补偿状态）
  - `knowledge_bases`: `retrieval_config_json`（新增可选键 `use_summary_routing=false`, `summary_trust_policy="approved_only"`）, `summary_config_json`
- **Alembic 兼容性验证（IT27）**：`scripts/quality_gate.py` 第 10 项与 `test_migration_compat.py` 均验证通过：
  - 单一 Alembic head；
  - 空库初始化 `alembic upgrade head` 通过；
  - 既有数据升级 / 安全降级 / 重升级全链路通过。

## 2. 部署与上线顺序（兼容平滑滚动）

1. **前置备份**：执行全量 PostgreSQL 逻辑/物理备份并在临时隔离库演练恢复（`server-acceptance.md` S02）。
2. **默认安全关闭**：上线后 `auto_summarize` 与 `use_summary_routing` 默认保持 `false`，不因部署、打开页面或切换配置触发存量历史文档回填或未授权模型付费调用。
3. **部署应用与 Worker**：保持现有三队列隔离（`atp_agent`, `atp_pipeline`, `atp_background`），验证 `knowledge_index` 与 `knowledge_summary` 路由至 `atp_background`。
4. **旧引用修复脚本纪律**：若目标库存在 V1 历史碰撞引用，必须先以 `--dry-run` 模式执行修复脚本并人工复核报告，经明确授权后方可执行 `--apply`。

## 3. 快速止损与回滚策略（严禁生产自动降级 Schema）

- **一级止损（零停机配置开关回滚）**：
  - 将知识库 `summary_config_json.auto_summarize` 设为 `false`，停止新增自动摘要入队，并由 Worker 二次复核拦截队列中尚未执行的自动摘要任务；
  - 将知识库 / Agent `use_summary_routing` 设为 `false`，SuperAgent 立即 100% 退回原有原始混合检索（零额外 LLM 调用，不影响阅读器、原文溯源与传统 RAG）。
- **二级回滚（应用镜像回退）**：
  - 因本次集成零新增表/零不可逆列变更，可直接回退后端与前端容器镜像至上一稳定版本，数据库保留所有已生成摘要与原始文档零数据丢失；
  - **严禁在生产环境执行 `alembic downgrade`**，以免破坏历史数据与审计轨迹。
