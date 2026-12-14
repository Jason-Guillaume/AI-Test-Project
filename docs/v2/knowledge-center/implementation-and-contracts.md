# Knowledge Center 架构设计与共享契约冻结文档

> **分支**：`feature/knowledge-center`（基于 `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）  
> **范围**：KC01–KC12 全量产品与工程能力  
> **状态**：契约已冻结，实施进行中

## 1. 基线与依赖校验

- **基线提交**：`dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`（`feature/runtime-reliability`）
- **Alembic 基线 Head**：`pipeline_attempt_history` -> 增量单头 `add_knowledge_center_tables`（27 字符）
- **后台队列路由**：复用 `backend/app/modules/execution/rq_routes.py` 中的 `BACKGROUND_QUEUE = "atp_background"`，新增 `knowledge_summary` 与 `knowledge_projection`。
- **现有 4 张核心 RAG 表**：`knowledge_bases`、`knowledge_documents`、`knowledge_document_versions`、`knowledge_chunks` 语义与检索流水线完全保留。

## 2. 数据库增量契约（仅 2 张新表 + 2 个可选配置列）

1. `knowledge_bases` 增量列：
   - `summary_model_id`（可空外键 `model_configs.id`，仅允许 `model_kind='chat'`）
   - `summary_config_json`（JSONB，默认 `{}`，自动摘要默认关闭 `auto_summarize=false`）
2. 新表 `knowledge_sections`（`backend/app/modules/knowledge/reader_models.py`）：
   - 内容版本绑定阅读投影，按 `(document_id, document_version, projection_revision, section_key)` 唯一约束。
   - 严禁拼叠重叠 RAG chunks 作为原文；`blocks_json` 记录有序块与 `unicode_codepoint_v1` 偏移坐标及 `excerpt_hash`。
   - 解析器/投影指纹变化时原子切换 `is_active` 与 `retired_at`；纯向量重建不影响阅读投影。
3. 新表 `knowledge_summaries`（`backend/app/modules/knowledge/reader_models.py`）：
   - 不可变修订，支持 `section | document | topic | base` 四级作用域。
   - 生成状态（`not_generated | queued | running | ready | partial | failed | cancelled | stale`）与审核状态（`not_reviewed | approved | rejected`）严格正交。
   - 发布前执行 CAS 校验（`input_manifest_hash` + `job_id` + 文档未删 + 项目权限），审核使用 `review_revision` 乐观锁。
   - 严禁将摘要写回 `knowledge_chunks`。

## 3. 证据锚点契约（`unicode_codepoint_v1`）

```json
{
  "evidence_id": "e1",
  "document_id": 42,
  "document_version": 3,
  "content_hash": "sha256...",
  "projection_revision": "proj:...",
  "section_id": 120,
  "block_id": "b-0",
  "start_offset": 0,
  "end_offset": 64,
  "coord_system": "unicode_codepoint_v1",
  "page_number": 12,
  "excerpt_hash": "sha256...",
  "chunk_ids": [241]
}
```

- 偏移坐标系为规范化块文本的 Python Unicode 码点索引；页码不可用时必须显式返回 `null`（前端显示「页码不可用」）。
- 服务端解析证据时严格校验 `project_id`、未软删、章节归属与 `excerpt_hash`，绝不静默替换为新版本原文。

## 4. 状态机与失效规则

```mermaid
stateDiagram-v2
    [*] --> not_generated
    not_generated --> queued: 提交摘要任务
    queued --> running: Worker 认领
    running --> ready: 全部分片校验通过
    running --> partial: 部分分片失败(披露覆盖度)
    running --> failed: 校验/调用失败
    queued --> cancelled: 用户取消
    running --> cancelled: 用户取消/租约失效
    ready --> stale: 文档新版本/重解析/配置变更
    partial --> stale: 文档新版本/重解析
    stale --> queued: 显式重新生成(新建修订)
    failed --> queued: 显式重试
```

## 5. REST API 增量契约（`/api/v1/projects/{project_id}/knowledge/...`）

| 方法与路径 | 用途 | 最低权限 |
|---|---|---|
| `GET /overview` | 知识概览（真实计数、零分母 `null`、主题卡片、最近变更、独立健康） | `viewer` |
| `GET /catalog` | 分页文档目录（默认 20，最大 100，无大正文/向量） | `viewer` |
| `GET /documents/{id}` | 受保护文档详情（版本、投影、当前摘要、关联资产数） | `viewer` |
| `GET /documents/{id}/sections` | 分页章节树节点（支持 `version` 与 `parent_section_id`） | `viewer` |
| `GET /documents/{id}/content` | 有界规范化原文块分页（字节上限 64KB） | `viewer` |
| `GET /documents/{id}/sections/{section_id}` | 章节详情、原文块、当前摘要与证据列表 | `viewer` |
| `GET /documents/{id}/chunk-page` | 有界技术切片分页（最大 100） | `viewer` |
| `GET /documents/{id}/version-page` | 有界历史版本分页与单版本详情 | `viewer` |
| `GET /documents/{id}/compare` | 双版本原文/摘要有界对比 | `viewer` |
| `GET /evidence/resolve` | 不可变原文证据解析（校验权限与 `excerpt_hash`） | `viewer` |
| `GET /summaries` | 作用域摘要当前态与历史修订分页 | `viewer` |
| `POST /summary-jobs/preview` | 批量/单范围摘要预览与预算估算（默认上限 20 篇，零调用） | `tester` |
| `POST /summary-jobs` | 幂等入队 `knowledge_summary` 后台任务 | `tester` |
| `GET /summary-jobs/{job_id}` | 摘要任务进度、覆盖度与脱敏用量 | `viewer` |
| `POST /summary-jobs/{job_id}/cancel` | 取消摘要任务 | `tester` |
| `POST /summary-jobs/{job_id}/retry` | 重试摘要任务 | `tester` |
| `POST /summaries/{summary_id}/review` | 审核通过/驳回（乐观锁 `expected_review_revision`） | `tester` |
| `GET /documents/{id}/related-assets` | 真实同步来源关联业务资产 | `viewer` |
| `POST /handoff/preview` | SuperAgent 知识交接 Scope Manifest 预览与校验 | `viewer` |

## 6. 复用与兼容承诺

- 保留全部既有 `/bases`、`/documents`、`/chunks`、`/versions`、`/search` 等旧接口与响应类型。
- 复用 `model_lookup.py`（SQLAlchemy Core）解析 `chat` 摘要模型，严禁 `knowledge` 反向导入 `agents`。
- 复用 `PageContext`、`SuperAgentPanel`、`context_resolver.py` 与现有草稿审批流，绝不新建第二套聊天框或 Agent Runtime。
