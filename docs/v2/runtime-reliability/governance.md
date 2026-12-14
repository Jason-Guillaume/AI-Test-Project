# Agent 依赖边界与历史计划保留

[当前入口](../current.md) · [历史记录](../history.md)

## Agent 模块与可移动边界

基于 `c925221` 的集成工作区，在移动前清点 [agents](../../../backend/app/modules/agents/) 目录。顶层有 94 个 Python 文件，含空的包入口。按 AST 统计 `from app.modules.agents.<模块> import …`，同一源模块和目标模块只计一次，得到 404 条边。该口径包含函数内导入，未覆盖字符串、动态导入或域外调用，不能单独用于判断循环或兼容性。

| 边界 | 依赖与必须保留的接口 |
| --- | --- |
| 注册 | `app.main` → `agents.router` → models、governance、sessions、superagent 四个子路由。SuperAgent 聚合会话、产物、上下文、收件箱等路由。包入口没有公开重导出。 |
| ORM | [Alembic 环境](../../../backend/alembic/env.py)显式加载 `models`、`workspace_models`、`closure_models`。保留三个导入路径及同一 Base 元数据，避免重复注册。 |
| 会话 | `conversation_router` 连接服务与重连。重连依赖事件历史、流中心和事件封装。保持活动中的读写协议和持久 ID 含义一致。 |
| 调度 | `workspace_dispatch` 负责节点，`durable_planning` 负责规划，`review_recovery` 负责评审恢复。保留数据库声明的任务类型和 Redis 中已序列化的调用路径。 |
| 上下文 | `context_resolver` → `context_asset_queries`，`context_scope_resolver` → `context_directory_expander`。两个叶模块各有一个域内调用方，均只依赖标准库、SQLAlchemy 及其他领域模型。 |

优先迁移上述两个叶模块至 `agents/context/`，更新两个解析器的导入，保留解析器对外契约。全仓库搜索未发现叶模块名出现在配置、迁移种子、队列入口或外部测试导入中。生产持久配置未读取。迁移由集成负责人在运行时回归通过后单独提交，不与行为修复混合。验证时运行 [上下文范围测试](../../../backend/tests/agents/test_context_scope_e1.py)、[工具与技能范围测试](../../../backend/tests/agents/test_tools_skills_context_scope.py)、完整门禁及 Worker 启动检查。若发现外部绑定，先保持原路径，待配置迁移完成、所有旧作业排空并验证回滚后再移除兼容导出。

### 序列化路径核对

使用安装的 RQ `DefaultSerializer` 往返序列化本地构造的 `(路径, None, 参数, {})`，再以 `rq.utils.import_attribute` 和 `inspect.signature(...).bind` 验证下列五项均可解析。导入应用后生成 OpenAPI 得到 411 个路径。这是迁移前工作区检查，未调用作业或消费已有 Redis 消息。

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
