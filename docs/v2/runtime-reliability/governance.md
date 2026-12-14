# Agent 依赖边界与历史计划保留

[当前入口](../current.md) · [历史记录](../history.md)

## Agent 模块与可移动边界

在运行时冻结提交 `ef03f39` 之上完成首轮低风险纯叶模块迁移。迁移前 [agents](../../../backend/app/modules/agents/) 顶层有 94 个 Python 文件（含空包入口），AST 统计域内导入边 404 条；迁移后顶层为 91 个 Python 文件，新增 `context/` 与 `artifacts/` 两个轻量子包（共 5 个文件，目录总计 96 个 Python 文件）。

| 边界 | 依赖与必须保留的接口 |
| --- | --- |
| 注册 | `app.main` → `agents.router` → models、governance、sessions、superagent 四个子路由。SuperAgent 聚合会话、产物、上下文、收件箱等路由。包入口没有公开重导出。 |
| ORM | [Alembic 环境](../../../backend/alembic/env.py)显式加载 `models`、`workspace_models`、`closure_models`。保留三个导入路径及同一 Base 元数据，避免重复注册。 |
| 会话 | `conversation_router` 连接服务与重连。重连依赖事件历史、流中心和事件封装。保持活动中的读写协议和持久 ID 含义一致。 |
| 调度 | `workspace_dispatch` 负责节点，`durable_planning` 负责规划，`review_recovery` 负责评审恢复。保留数据库声明的任务类型和 Redis 中已序列化的调用路径。 |
| 上下文（已归组） | `context_resolver` → `context/asset_queries.py`，`context_scope_resolver` → `context/directory_expander.py`。两个叶模块各有一个域内调用方，均只依赖标准库、SQLAlchemy 及其他领域模型，已迁入 `agents/context/`。 |
| 产物（已归组） | `artifact_service` → `artifacts/diff.py`。纯差异计算叶模块，零 `app.*` 依赖且仅有唯一域内调用方，已迁入 `agents/artifacts/`。 |

本次迁移仅作纯机械移动与唯一调用方导入更新，未混入行为改动，未保留无意义旧路径空壳 shim。全仓库检索确认上述 3 个叶模块未出现在配置、迁移种子、队列入口或外部测试导入中；`context/__init__.py` 与 `artifacts/__init__.py` 仅保留文档字符串，不触发循环导入。后续若继续归组更高入度模块，须在运行时回归通过后单独提交，并在确认无外部绑定后再移除兼容导出。

### 序列化路径与入口核对（迁移后）

迁移完成后在隔离工作区实测以下三项均通过（未调用真实作业或消费已有 Redis 消息）：

- **应用入口与 OpenAPI**：`app.main:app` 与 `app.main:create_app()` 均正常加载，生成 OpenAPI 路径数均为 411 个。
- **Alembic 迁移头**：`alembic heads` 返回唯一头部 `pipeline_attempt_history (head)`。
- **RQ 序列化路径**：使用安装的 RQ `DefaultSerializer` 往返序列化本地构造的 `(路径, None, 参数, {})`，再以 `rq.utils.import_attribute` 和 `inspect.signature(...).bind` 验证下列五项全部可解析且签名匹配：

| 调用路径（均以 app.modules. 开头） | 位置参数 |
| --- | --- |
| `execution.engine.execute_job_by_id` | Job ID |
| `agents.durable_planning.execute_durable_plan_job` | Job ID、认领标识 |
| `agents.workspace_dispatch.execute_workspace_job` | Job ID、认领标识 |
| `agents.review_recovery.execute_durable_review_job` | Worker ID、认领标识、尝试号 |
| `agents.durable_planning.execute_durable_review_job` | 同上，历史导出仍指向 review_recovery |

## 旧测试计划的生命周期

两表归类为**兼容保留**。在 [ORM](../../../backend/app/modules/test_management/models.py) 中仍映射 TestPlan 和 TestPlanItem。未发现现行业务服务直接创建或更新计划及明细。以下外键经 2026-12-14 临时 PostgreSQL 验收库 `browser_test` 的只读事务查询确认，版本为 `pipeline_attempt_history`。

| 表 | 关联和处置 |
| --- | --- |
| test_plans | project_id 引用 projects，删除项目级联。environment_id、owner_user_id 分别引用 environments 和 users，删除时置空。保留版本、状态、归档和软删除时间、执行模式、并发数、execution_params。 |
| test_plan_items | plan_id、scope_id、suite_id、case_id、scenario_id 分别引用 test_plans、test_scopes、test_suites、test_cases、business_scenarios，均级联删除。保留 sort_order。 |
| defects | linked_plan_id 引用 test_plans，删除计划时置空。[缺陷服务](../../../backend/app/modules/defects/defect_service.py)仍在创建、更新时校验同项目归属，列表允许按关联计划筛选。 |

`test_runs.plan_id` 和 `test_execution_sets.source_plan_id` 是无外键的来源标识。运行服务仍可接收 plan_id，报告经 run_id 关联运行。缺陷引用、历史报告和执行集均需保留。隔离库两张旧表各 0 行，运行、缺陷、执行集中的非空计划引用各 0 行。这里只统计测试库，不据此推断现场使用情况。

[迁移目录](../../../backend/alembic/versions/)中的 `0002_p2_p3_testing` 创建两表，`0004_quality_mgmt` 增加缺陷关联，`0004_test_mgmt_domain` 补充计划生命周期及范围和场景关联，`add_business_workflow_closure` 引入执行集来源。保留全部迁移语义。

未来若评估退役，由业务负责人确认保留期、审计冻结和所有历史消费者。经授权后，在受控目录执行[只读快照](../../../scripts/export_legacy_test_plans.py)，核对行数、按计划聚合的运行和 SHA-256，并独立备份数据库和报告存储。导出可能含敏感执行参数，不放入仓库。快照仅含聚合运行信息，不能替代完整备份。先在隔离环境恢复并比对关联、顺序、历史报告、缺陷筛选、执行集来源及旧版本可读性，再单独申请迁移和回滚窗口。当前无删表或清理步骤。
