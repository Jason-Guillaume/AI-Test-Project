# AI-Test-Project V2 · SuperAgent 协作工作空间文档总索引

## 本轮整改

最新进度见 [整改进度](remediation-progress.md)，发布条件见 [发布门禁](remediation-release.md)。

> **工作分支**：`feature/v2-superagent-workspace`（基于 `rebuild/v2` `@ 830a0c83756904226e7b7ceb45a8077fd2eddc02` 并完整保留本地已有 29 项未提交基线修改）  
> **目标定位**：升级 AI-Test-Project V2，使测试工程师在同一项目工作空间内既可手工操作全部测试资产，也可将受权任务委派给 SuperAgent，多角色并发执行后在共享编辑器中修改/比对/审核草稿，并幂等入库至真实业务服务。  
> **单一事实来源原则**：每项事实只在其归属文档维护，其余文档通过相对链接引用，不重复抄写。

---

## 1. 进度与基线审计（P0）

| 文档 | 职责范围 |
| --- | --- |
| [development-progress.md](./development-progress.md) | 仓库基线快照、工作树保留记录、设计资产缺口日志、分阶段里程碑推进、提交 ID、问题修复与下一步可执行项 |
| [current-capability-audit.md](./current-capability-audit.md) | UI → API → Service → ORM → 迁移 → 测试的端到端现状盘点（含状态标记、真实缺陷、重复代码与文档漂移） |
| [feature-migration-matrix.md](./feature-migration-matrix.md) | 既有全量业务能力到 SuperAgent 工作空间的归属、保留操作、缺口补齐与验收映射 |
| [route-migration-matrix.md](./route-migration-matrix.md) | 旧路由/现有路由 → 目标导航路由、参考图、原型视图、复用组件、API、权限与浏览器测试 ID 全表 |
| [open-source-reuse-matrix.md](./open-source-reuse-matrix.md) | 39 个上游开源仓库与 4 个公开产品参考的版本、Commit、LICENSE 核验与引入/拒绝决策台账 |

---

## 2. 产品设计与冻结架构契约（P1）

| 文档 | 职责范围 |
| --- | --- |
| [product-architecture.md](./product-architecture.md) | 平台整体分层、双空间与项目级 AI 资源治理边界、数据与控制流全景 |
| [frontend-design-system.md](./frontend-design-system.md) | 设计 Token、尺寸规格、主题联动、共享组件模板、ArtifactRegistry 与缺失路由参考原型索引 |
| [supervisor-architecture.md](./supervisor-architecture.md) | Supervisor 快速对话入口、自动意图路由、可选 Planner 规划与结构化 DAG 计划校验契约 |
| [worker-runtime.md](./worker-runtime.md) | 一层动态角色 Worker 模板实例化、上下文/工具/预算隔离、Reviewer 独立复审与返修熔断 |
| [model-routing.md](./model-routing.md) | 组织级供应商与模型中心、跨厂商角色路由、能力探针、估算/真实成本拆分与降级策略 |
| [task-scheduler.md](./task-scheduler.md) | 复用 `Job`/`JobEvent` 的父子任务与 DAG 并发调度、状态机扩展、安全检查点暂停与重启恢复 |
| [event-contract.md](./event-contract.md) | 持久化唯一事件 ID 的 SSE 事件家族、游标断线续传、快照对账与客户端去重契约 |
| [context-contract.md](./context-contract.md) | 前端 `PageContext` 提示字段与服务端权威二次鉴权、版本校验、脱敏装配契约 |
| [human-in-the-loop.md](./human-in-the-loop.md) | 计划确认、信息补充、高风险审批、产物审核与持久化 Inbox 契约（绑定作用域/版本防重放） |
| [artifact-lifecycle.md](./artifact-lifecycle.md) | 结构化产物草稿、版本修订、乐观锁防覆盖、局部采纳/Diff/回滚与业务服务幂等入库契约 |
| [database-migration.md](./database-migration.md) | 新增表/增量列设计、Alembic 迁移链（接续 `drop_ai_evaluation_tables`）、外键索引与回滚验证 |
| [permission-matrix.md](./permission-matrix.md) | 平台管理员、组织角色、项目维护者（`owner`）、测试者（`tester`）与只读成员（`viewer`）统一权限矩阵 |

---

## 3. 原型、证据与验收交付（P7–P8）

| 路径 | 职责范围 |
| --- | --- |
| [prototype/index.html](./prototype/index.html) | 覆盖全部 15 个原始设计视图与全部未覆盖路由的可交互 HTML 原型（明确标注演示模拟数据） |
| [screenshots/reference/](./screenshots/reference/) | 缺失路由与关键状态（编辑/查看/人工介入/加载/空态/无权限/报错）的独立参考设计截图 |
| [screenshots/actual/](./screenshots/actual/) | 真实运行的 Playwright 浏览器端到端验收实景截图（多主题、1440/1920/2560 与窄窗） |
| [test-plan.md](./test-plan.md) | 后端、集成、安全、性能、Playwright 与 7 条核心验收旅程测试计划 |
| [test-results.md](./test-results.md) | 真实测试输出、性能对比基线与 7 条验收旅程可复现证据记录 |
| [known-issues.md](./known-issues.md) | 已知限制、缺失外部凭据验证缺口、残余风险与后续演进项 |
| [final-delivery.md](./final-delivery.md) | 最终交付总报告（提交记录、代码增量、迁移、部署启动命令、验收结论与下一步） |
