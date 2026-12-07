# 数据库迁移、遗留测试计划处置与回滚验证报告

## 1. 迁移策略与安全红线

- **目标修订版**：`add_business_workflow_closure`（`down_revision = add_rag_ecosystem_cols`，文件 `backend/alembic/versions/add_business_workflow_closure_tables.py`）。
- **零破坏性变更原则**：
  1. 不删除既有 `test_plans`、`test_plan_items` 表及 `test_runs.plan_id` 列：保留为只读历史元数据，确保全部历史运行、结果、缺陷与报告链接完好可查且支持可逆回滚。
  2. 既有用例的 `api_definition_id` 与 `scenario_id` 在迁移时以 `ON CONFLICT DO NOTHING` 自动幂等回填为 `test_case_execution_links (provenance='migrated', coverage_role='full')`，原列保留供回滚。
  3. 绝不静默将历史 `test_plans` 自动转为活跃执行集或触发运行；仅通过只读脚本 `scripts/export_legacy_test_plans.py` 输出带计数与 SHA-256 校验和的快照及人工复核映射预览。

## 2. 新增数据结构摘要

| 对象 | 用途 | 关键约束与索引 |
| --- | --- | --- |
| `test_execution_sets` | 可选轻量执行集 | `project_id`、`version`（乐观锁）、`source_plan_id`、`archived_at` |
| `test_execution_set_members` | 执行集成员（引用用例或目录） | `uq_execution_set_member_case`、`uq_execution_set_member_suite`、`ck_execution_set_member_target`（二选一互斥） |
| `test_case_execution_links` | 用例与可执行资产类型化多对多关联 | `uq_case_execution_link (case_id, asset_type, asset_id)`、`ix_case_execution_links_asset` |
| `automation_tests` | 代码优先独立自动化测试身份 | `uq_automation_test_identity (project_id, source_key, canonical_key, parameter_key)`、`alias_of_id` |
| `automation_ingestions` | 幂等结果导入台账 | `uq_automation_ingestion (project_id, source_key, run_identity, input_checksum)`、`parser_version`、`unresolved_json` |
| `test_results` 新增列 | 重试与代码身份追溯 | `automation_test_id`（带索引）、`attempt_no`、`is_final`、`executed_by` |
| `pipelines` 新增列 | 流水线归档时间戳 | `archived_at`（归档后关闭定时并递增 `schedule_revision`） |

## 3. 迁移前只读导出与对账工具

```bash
python3 scripts/export_legacy_test_plans.py \
  --database-url "<TARGET_DATABASE_URL>" \
  --output legacy_test_plans_snapshot.json \
  --mapping-preview
```

- 只读导出 `test_plans`、`test_plan_items` 与按 `plan_id` 分组的历史 `test_runs` 统计；
- 输出三组规范化 JSON SHA-256 校验和（`test_plans_sha256`、`test_plan_items_sha256`、`historical_runs_sha256`）；
- `--mapping-preview` 校验同项目活跃用例、去重并显式列出未映射条目（已删除/跨项目/空计划），供人工评审后按需创建执行集。

## 4. 独立库实测备份、升降级与回滚证据

实测环境：本地 PostgreSQL 16（`atp-v2-postgres`，独立临时库 `atp_bwc_rollback_test`，未触碰任何开发/生产库），造数 1 个历史计划 + 1 条计划成员 + 1 条历史计划运行：

| 验证阶段 | Alembic 版本 | 计数 (`plans/items/runs`) | SHA-256 校验和与前态一致 | 结果 |
| --- | --- | --- | --- | --- |
| 1. 升级前快照导出 | `add_rag_ecosystem_cols` | `1 / 1 / 1` | 基准：`b6724fe4...` / `560403ff...` / `a31fa427...` | PASS |
| 2. `pg_dump -Fc` 逻辑备份 | `add_rag_ecosystem_cols` | 备份体积 **507,844 bytes** | — | PASS |
| 3. `alembic upgrade head` | `add_business_workflow_closure` | `1 / 1 / 1` | 3 组校验和 100% 一致 | PASS |
| 4. `alembic downgrade add_rag_ecosystem_cols` | `add_rag_ecosystem_cols` | `1 / 1 / 1` | 3 组校验和 100% 一致 | PASS |
| 5. 再次 `alembic upgrade head` | `add_business_workflow_closure` | `1 / 1 / 1` | 3 组校验和 100% 一致 | PASS |
| 6. 删库重建 → `pg_restore` → `upgrade head` | `add_business_workflow_closure` | `1 / 1 / 1` | 3 组校验和 100% 一致 | PASS |
| 7. 门禁空库全量初始化 | `head` | 空库从 `0001_v2_baseline` 全链跑通 | `quality_gate.py` 检查项 #9 | PASS |

## 5. 生产/测试服务器回滚预案

1. 停写或开启维护窗口，先运行 `scripts/export_legacy_test_plans.py --output pre_migration.json --mapping-preview` 与 `pg_dump -Fc`。
2. 如升级后出现阻断异常：先回滚后端/前端容器镜像，再视是否保留新增表决定执行 `alembic downgrade add_rag_ecosystem_cols` 或直接从 `pg_dump` 逻辑备份恢复。
3. 严禁在本发布阶段手动执行 `DROP TABLE test_plans / test_plan_items`；待线上稳定运行并完成历史归档确认后再通过独立审批迁移清理。
