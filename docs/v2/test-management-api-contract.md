# 测试管理与业务场景体系：REST API 契约文档

> 基础路径：`/api/v1`；鉴权方式：`Authorization: Bearer <JWT>`；权限分层：`viewer`（只读）、`tester`（读写/执行/审核/恢复）、`owner`（物理彻底清理）。跨项目越权或资源不存在统一返回 `404` / `403`。

## 1. 测试需求、测试范围、测试策略与覆盖率追踪

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/test-requirements` | `viewer` | 分页查询需求（支持 `keyword`/`status`/`priority`） |
| `POST` | `/projects/{project_id}/test-requirements` | `tester` | 创建测试需求（编号项目内唯一，含知识库引用 `knowledge_refs`） |
| `POST` | `/projects/{project_id}/test-requirements/import` | `tester` | 批量导入需求（支持 `duplicate_strategy=skip\|overwrite`） |
| `PATCH` | `/projects/{project_id}/test-requirements/{requirement_id}` | `tester` | 更新需求 |
| `DELETE` | `/projects/{project_id}/test-requirements/{requirement_id}` | `tester` | 软删除需求（进入回收站） |
| `GET` | `/projects/{project_id}/test-scopes` | `viewer` | 查询测试范围列表（支持按 `requirement_id` 过滤） |
| `GET` | `/projects/{project_id}/test-scopes/tree` | `viewer` | 查询树形测试范围结构 |
| `POST` | `/projects/{project_id}/test-scopes` | `tester` | 创建测试范围（支持 `parent_id` 层级） |
| `PATCH` | `/projects/{project_id}/test-scopes/{scope_id}` | `tester` | 更新测试范围（内置循环引用拦截） |
| `DELETE` | `/projects/{project_id}/test-scopes/{scope_id}` | `tester` | 软删除测试范围 |
| `GET` | `/projects/{project_id}/test-strategies` | `viewer` | 查询测试策略列表 |
| `POST` | `/projects/{project_id}/test-strategies` | `tester` | 创建测试策略（测试类型、准入/准出标准、风险） |
| `PATCH` | `/projects/{project_id}/test-strategies/{strategy_id}` | `tester` | 更新测试策略 |
| `DELETE` | `/projects/{project_id}/test-strategies/{strategy_id}` | `tester` | 软删除测试策略 |
| `GET` | `/projects/{project_id}/test-coverage` | `viewer` | 获取 需求→范围→策略→测试点→用例→最近执行结果 全链路覆盖率矩阵 |

## 2. 测试点管理

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/test-points` | `viewer` | 分页查询测试点（支持 `requirement_id`/`scope_id`/`strategy_id`/`keyword`） |
| `POST` | `/projects/{project_id}/test-points` | `tester` | 创建测试点 |
| `PATCH` | `/projects/{project_id}/test-points/{point_id}` | `tester` | 更新测试点 |
| `DELETE` | `/projects/{project_id}/test-points/{point_id}` | `tester` | 软删除测试点 |

## 3. 测试用例、版本快照、批量操作与多格式导入导出

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/test-cases` | `viewer` | 分页查询用例（支持套件/需求/范围/测试点/类型/分类/优先级/状态/标签/关键词/归档筛选） |
| `POST` | `/projects/{project_id}/test-cases` | `tester` | 创建测试用例并生成 v1 快照 |
| `GET` | `/projects/{project_id}/test-cases/{case_id}` | `viewer` | 获取测试用例详情 |
| `PATCH` | `/projects/{project_id}/test-cases/{case_id}` | `tester` | 更新测试用例，版本号递增并记录完整快照 |
| `GET` | `/projects/{project_id}/test-cases/{case_id}/revisions` | `viewer` | 查询用例历史版本快照列表 |
| `POST` | `/projects/{project_id}/test-cases/{case_id}/rollback/{target_version}` | `tester` | 回滚至指定历史版本（生成递增新版本号保证版本一致性） |
| `POST` | `/projects/{project_id}/test-cases/{case_id}/clone` | `tester` | 复制测试用例（支持跨套件目标与自定义标题） |
| `POST` | `/projects/{project_id}/test-cases/{case_id}/review` | `tester` | 单条用例评审（`approved`/`rejected`） |
| `POST` | `/projects/{project_id}/test-cases/{case_id}/archive` | `tester` | 归档测试用例 |
| `POST` | `/projects/{project_id}/test-cases/{case_id}/restore` | `tester` | 恢复归档测试用例 |
| `POST` | `/projects/{project_id}/test-cases/batch-update` | `tester` | 批量更新（套件/需求/范围/测试点/分类/优先级/评审状态/标签/归档） |
| `POST` | `/projects/{project_id}/test-cases/batch-delete` | `tester` | 批量软删除（进入统一回收站） |
| `POST` | `/projects/{project_id}/test-cases/import/preview` | `tester` | 导入预览（支持 `csv`/`xlsx`/`xmind`、`field_mapping`、数据校验、重复识别、失败明细） |
| `POST` | `/projects/{project_id}/test-cases/import/confirm` | `tester` | 确认导入（支持 `duplicate_strategy=skip\|overwrite\|create_new` 与 `partial_success=true\|false`） |
| `GET` | `/projects/{project_id}/test-cases/export?format=xlsx\|csv\|xmind` | `viewer` | 统一多格式导出（Excel / CSV / XMind） |
| `GET` / `POST` | `/projects/{project_id}/test-cases/{export-excel,import-excel}` | `viewer`/`tester` | 向后兼容既有 Excel 导入导出端点 |

## 4. 用例生成与人工审核闭环（与 Agent Runtime 协作）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/generation-batches` | `viewer` | 查询生成批次列表（支持按 `target_type`/`requirement_id` 过滤） |
| `POST` | `/projects/{project_id}/generation-batches` | `tester` | 创建测试点或用例生成批次（自动执行重复识别，仅保存为待审草稿，绝不直接写入正式库） |
| `GET` | `/projects/{project_id}/generation-batches/{batch_id}` | `viewer` | 获取生成批次与全部草稿明细（含相似度与重复资产 ID） |
| `POST` | `/projects/{project_id}/generation-batches/{batch_id}/review` | `tester` | 单条/批量审核草稿（`accepted`/`rejected`/`modified`，修改后接受） |
| `POST` | `/projects/{project_id}/generation-batches/{batch_id}/commit` | `tester` | 将已通过审核草稿正式入库（防重复提交、支持 `skip_duplicates`、绝不覆盖既有正式资产） |

## 5. 可编排业务场景

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/scenarios` | `viewer` | 查询业务场景列表 |
| `POST` | `/projects/{project_id}/scenarios` | `tester` | 创建业务场景（支持 `preconditions`/`setup_steps`/`steps`/`teardown_steps`/`assertions`/`stop_on_failure`）并记录 v1 快照 |
| `GET` | `/projects/{project_id}/scenarios/{scenario_id}` | `viewer` | 获取业务场景详情 |
| `PATCH` | `/projects/{project_id}/scenarios/{scenario_id}` | `tester` | 更新业务场景（版本号递增并记录新快照） |
| `DELETE` | `/projects/{project_id}/scenarios/{scenario_id}` | `tester` | 软删除业务场景 |
| `GET` | `/projects/{project_id}/scenarios/{scenario_id}/revisions` | `viewer` | 查询业务场景版本快照历史 |
| `POST` | `/projects/{project_id}/scenarios/{scenario_id}/execute` | `tester` | 执行业务场景（走统一 `ExecutionService`，记录版本快照与完整步骤日志，支持 `idempotency_key` 防重复提交） |

## 6. 测试套件与测试计划

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/test-suites` / `/tree` | `viewer` | 平铺或树形查询测试套件（树节点含 `case_count`） |
| `POST` / `PATCH` / `DELETE` | `/projects/{project_id}/test-suites[/{suite_id}]` | `tester` | 测试套件创建、更新（防环）、软删除 |
| `POST` | `/projects/{project_id}/test-suites/{suite_id}/reorder-cases` | `tester` | 编排套件内用例执行顺序 |
| `GET` / `POST` | `/projects/{project_id}/test-suites/{suite_id}/{runs,execute}` | `viewer`/`tester` | 查询套件历史运行、触发套件执行 |
| `GET` / `POST` | `/projects/{project_id}/test-plans` | `viewer`/`tester` | 查询/创建测试计划（支持 `scope_ids`/`suite_ids`/`case_ids`/`scenario_ids`、环境、并发策略、执行参数） |
| `GET` / `PATCH` / `DELETE` | `/projects/{project_id}/test-plans/{plan_id}` | `viewer`/`tester` | 获取计划详情、更新（计划版本 `version` 自动递增）、软删除 |
| `GET` | `/projects/{project_id}/test-plans/{plan_id}/runs` | `viewer` | 查询计划历史运行列表 |
| `POST` | `/projects/{project_id}/test-plans/{plan_id}/execute` | `tester` | 执行测试计划（统一写入 `Job`/`TestRun`/`TestResult`/`Report`） |
| `POST` | `/projects/{project_id}/test-plans/{plan_id}/runs/{run_id}/rerun-failed` | `tester` | 从指定历史运行提取失败用例并重跑，在 `summary_json.rerun_of_run_id` 建立关联 |
| `POST` | `/projects/{project_id}/test-runs/import-junit` | `tester` | 使用 `defusedxml` 安全导入 JUnit XML 测试结果 |

## 7. 统一软删除回收站

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/projects/{project_id}/recycle-bin` | `viewer` | 查询已软删除资源（支持按 `resource_type` 筛选 8 类测试资产） |
| `POST` | `/projects/{project_id}/recycle-bin/restore` | `tester` | 批量恢复软删除资源 |
| `POST` | `/projects/{project_id}/recycle-bin/purge` | `owner` | 物理彻底清理回收站中资源（仅项目 owner） |
