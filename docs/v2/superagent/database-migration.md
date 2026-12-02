# 数据库迁移契约（接续 `drop_ai_evaluation_tables`）

## 本轮整改

整改复用现有列，迁移 Head 仍为 add_superagent_workspace_tables。Job 记录 RQ 投递试次和租约，Worker 表继续作为工作台投影。

> **铁律**：严禁修改任何已发布迁移的 `revision`、`down_revision` 与历史语义；所有新迁移使用「动词 + 业务实体」纯英文 `snake_case` 命名，且必须通过 `alembic upgrade head -> downgrade -1 -> upgrade head` 与空库初始化验证。

## 1. 新迁移脚本规划

- **文件名**：`backend/alembic/versions/add_superagent_workspace_tables.py`
- **`revision`**：`add_superagent_workspace_tables`
- **`down_revision`**：`drop_ai_evaluation_tables`（当前唯一 HEAD）

## 2. 既有表增量列变更（严格向后兼容，全部给安全默认值或可空）

| 既有表 | 新增列 / 索引 / 约束变更 | 用途 |
| --- | --- | --- |
| `jobs` | `parent_job_id (FK jobs.id SET NULL, idx)`, `root_job_id (FK jobs.id SET NULL, idx)`, `phase (VARCHAR(32), default='queued')`, `status_reason (TEXT, default='')`, `pause_requested (BOOL, default=false)`, `role_name (VARCHAR(64), default='')`, `attempt_no (INT, default=1)`, `effective_config_json (JSONB, default='{}')`, `usage_json (JSONB, default='{}')` | 父子任务树、14 态细分阶段、安全检查点暂停、配置快照与用量追溯 |
| `agent_configs` | `role_type (VARCHAR(32), default='worker')`, `fallback_model_id (FK model_configs.id SET NULL)`, `knowledge_base_ids (JSONB, default='[]')`, `execution_policy_json (JSONB, default='{}')`, `deleted_at (TIMESTAMPTZ, nullable, idx)` | 角色分类、备用模型、知识库绑定与软删除 |
| `agent_sessions` | `page_context_json (JSONB, default='{}')`, `active_task_id (INT, nullable, idx)`, `revision (INT, default=1)` | 页面上下文快照、活跃任务关联与会话并发乐观锁 |
| `agent_approvals` | `task_id (INT, nullable, idx)`, `worker_run_id (INT, nullable, idx)`, `job_id (FK jobs.id SET NULL)`, `scope_version (INT, default=1)`, `risk_level (VARCHAR(24), default='side_effect_high')`, `target_env (VARCHAR(80), default='')`, `impact_summary (TEXT, default='')`, `version (INT, default=1)` | 审批范围版本绑定、影响面展示与并发防重放乐观锁 |
| `model_configs` | `estimated_cost_usd (DOUBLE PRECISION, default=0.0)`, `capability_probe_json (JSONB, default='{}')` | 估算成本分离与三项能力探针最近实测结果 |
| `api_definitions` | 删除旧全表唯一约束 `uq_api_def_project_method_path`，替换为部分唯一索引 `uq_api_def_active_project_method_path ON (project_id, method, path) WHERE deleted_at IS NULL` | 修复软删除接口后无法重建或恢复同路径接口的 `IntegrityError` |

## 3. 新增业务表（共 10 张，迁移后全库物理表由 75 张变为 85 张）

1. **`agent_teams`**（项目级团队配置与预算/并发/返修策略，支持软删 `deleted_at` 与版本）
2. **`agent_config_revisions`**（统一不可变配置版本快照表，服务于 `team`/`agent`/`skill` 版本发布与回滚）
3. **`superagent_tasks`**（任务中心聚合表，关联 `agent_sessions`、`jobs`、`agent_teams` 快照与页面上下文）
4. **`superagent_plan_revisions`**（版本化结构化 DAG 计划表，唯一约束 `(task_id, version_no)`）
5. **`superagent_worker_runs`**（任务作用域一层动态 Worker 实例，关联 `jobs.id` 与执行/模型/重试/用量）
6. **`superagent_human_requests`**（持久化人工介入请求与 Inbox，覆括 `plan_confirm`/`missing_input`/`risk_approval`/`artifact_review`）
7. **`superagent_artifacts`**（结构化草稿产物主表，带乐观锁 `version`、Reviewer 报告与幂等提交记录）
8. **`superagent_artifact_revisions`**（产物全量修订与隔离的 AI 建议表，唯一约束 `(artifact_id, revision_no)`）
9. **`superagent_events`**（持久化唯一自增游标 SSE 事件表，复合索引 `(task_id, id)` 与 `(session_id, id)`）
10. **`script_file_revisions`**（`automation` 模块脚本工作区文件版本快照与回滚表，复合索引 `(local_project_id, rel_path, revision_no)`）

> **门禁同步提醒**：本迁移落地后同步更新 `backend/tests/test_platform_governance_security.py` 的物理表一致性断言（保证 ORM 元数据与物理表严格对齐）。
