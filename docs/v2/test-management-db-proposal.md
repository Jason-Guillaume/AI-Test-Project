# 测试管理与业务场景体系：数据库变更提案

> 迁移脚本：[0004_test_mgmt_domain.py](file:///Users/a1/Desktop/ai-test-project-test-management/backend/alembic/versions/0004_test_mgmt_domain.py)  
> 依赖前驱版本：`0003_p4_p5_ai` → 目标版本：`0004_test_mgmt_domain`  
> 全平台表总数变化：`53` 张 → **`60` 张**（严格处于总控规范 40～60 张规划预算区间内，PostgreSQL 物理表与 SQLAlchemy ORM `Base.metadata` 100% 精确一致）。

## 1. 实体关系图（ER 图）

```mermaid
erDiagram
    projects ||--o{ test_requirements : "包含需求"
    projects ||--o{ test_scopes : "包含范围树"
    projects ||--o{ test_strategies : "包含策略"
    projects ||--o{ test_points : "包含测试点"
    projects ||--o{ case_generation_batches : "生成批次"
    projects ||--o{ test_suites : "包含套件树"
    projects ||--o{ test_cases : "包含用例"
    projects ||--o{ business_scenarios : "包含业务场景"
    projects ||--o{ test_plans : "包含计划"

    test_requirements ||--o{ test_scopes : "划定范围"
    test_requirements ||--o{ test_strategies : "制定策略"
    test_requirements ||--o{ test_points : "拆解测试点"
    test_requirements ||--o{ test_cases : "追踪用例"

    test_scopes ||--o{ test_scopes : "父子树形"
    test_scopes ||--o{ test_points : "范围归属"
    test_strategies ||--o{ test_points : "策略指导"
    test_points ||--o{ test_cases : "覆盖用例"

    case_generation_batches ||--o{ case_generation_drafts : "包含草稿"
    case_generation_drafts }o--o| test_points : "审核入库/重复识别"
    case_generation_drafts }o--o| test_cases : "审核入库/重复识别"

    test_suites ||--o{ test_suites : "父子树形"
    test_suites ||--o{ test_cases : "组织用例"
    test_cases ||--o{ test_case_revisions : "版本快照"

    business_scenarios ||--o{ business_scenario_revisions : "版本快照"
    test_plans ||--o{ test_plan_items : "范围/套件/用例/场景项"
```

## 2. 新增业务表清单（7 张）

| 表名 | 核心用途 | 关键外键与索引 | 软删除/生命周期 |
| --- | --- | --- | --- |
| `test_requirements` | 测试需求实体，记录来源与知识引用 | `FK(project_id CASCADE)`, `INDEX(project_id, code)`, `INDEX(deleted_at)` | `archived_at` + `deleted_at` |
| `test_scopes` | 树形测试范围（含 `in_scope` / `out_of_scope`） | `FK(project_id CASCADE)`, `FK(requirement_id SET NULL)`, `FK(parent_id CASCADE)` | `deleted_at` |
| `test_strategies` | 测试策略（测试类型、准入/准出、风险矩阵） | `FK(project_id CASCADE)`, `FK(requirement_id SET NULL)`, `FK(scope_id SET NULL)` | `deleted_at` |
| `test_points` | 测试点（连接需求/范围/策略与测试用例） | `FK(project_id CASCADE)`, `FK(requirement_id/scope_id/strategy_id/generation_batch_id SET NULL)` | `deleted_at` |
| `case_generation_batches` | 测试点/用例生成批次（对接 Agent 审核闭环） | `FK(project_id CASCADE)`, `FK(requirement_id/scope_id/strategy_id SET NULL)`, `INDEX(agent_session_id)` | 状态流转留痕 |
| `case_generation_drafts` | 生成草稿明细（审核决策、重复相似度、入库外键） | `FK(batch_id CASCADE)`, `FK(duplicate_case_id/committed_case_id/duplicate_point_id/committed_point_id SET NULL)`, `INDEX(batch_id, review_status)` | 随批次留痕 |
| `business_scenario_revisions` | 业务场景不可变版本快照 | `FK(scenario_id CASCADE)`, `FK(changed_by SET NULL)` | 不可变追加 |

## 3. 既有表字段扩展清单（5 张，向后兼容）

| 表名 | 新增字段 | 业务说明 |
| --- | --- | --- |
| `test_suites` | `deleted_at` | 接入统一软删除与回收站恢复 |
| `business_scenarios` | `preconditions`, `setup_steps`, `teardown_steps`, `assertions`, `tags`, `deleted_at` | 支撑完整业务场景前置、数据准备/清理、全局断言与回收站 |
| `test_cases` | `requirement_id`, `scope_id`, `test_point_id`, `generation_batch_id`, `category`, `knowledge_refs` | 补齐需求→范围→测试点→用例追踪、分类与知识引用 |
| `test_plans` | `version`, `execution_mode`, `max_concurrency`, `execution_params`, `archived_at`, `deleted_at` | 支撑计划版本、并发策略、执行参数、归档与回收站 |
| `test_plan_items` | `scope_id`, `scenario_id` | 支持按测试范围和业务场景直接编排测试计划 |

## 4. 迁移可逆性验证

已在独立 PostgreSQL 测试库 `testplatform_v2_tm_test` 实测执行：

```sh
alembic upgrade head && alembic downgrade -1 && alembic upgrade head
```

正向升级与反向回滚均无报错，且通过 `test_database_governance_physical_vs_orm_exact_match` 校验物理表与 ORM 模型 100% 匹配。
