# AI-Test V2 目标产品模型与导航契约

## 1. 核心产品裁决

1. **彻底下线测试计划（Test Plans）**：移除前后端创建、编辑、列表、搜索、执行及 Agent 工具调用入口；不以「发布计划」「必选测试周期」等别名换皮重建；保留与测试计划无关的 Agent 任务规划（Task Planning）。
2. **业务设计与执行实现解耦**：
   - **测试用例（TestCase）**：只表达测试意图、前置条件、步骤与预期结果；属于目录树（`TestSuite`），不重复拷贝。
   - **执行集（TestExecutionSet）**：用例库内的可选轻量复用清单，通过引用用例或目录（显式声明 `include_children`）实现多归属复用，不设独立一级菜单。
   - **可执行实现（Typed Execution Binding）**：通过 `TestCaseExecutionLink` 建立用例与专业资产（`api_definition`、`scenario`、`web_test`、`script`、`automation_test`、`security_target`）的多对多类型化关联，记录 `coverage_role (full/partial)`、`provenance (manual/label/migrated)` 与目标版本。
   - **不可变执行结果（Job / TestRun / TestResult / Artifact）**：每次执行（手工、直接运行选中用例/执行集、场景、流水线、代码结果导入）统一写入平台唯一执行协议，不把最新结论作为可变字段覆写用例设计。
3. **设计优先与代码优先双轨汇入同一结果历史**：

| 维度 | 设计优先路径（Design-first） | 代码优先路径（Code-first） |
| --- | --- | --- |
| 入口 | 需求 →（可选测试点）→ 业务用例 | Codeup / 既有 pytest / Playwright 仓库 |
| 组织方式 | 目录分类 + 可选执行集复用 | 稳定外部测试身份 `AutomationTest (source_key + canonical_key + parameter_key)` |
| 执行方式 | 手工逐步骤登记，或选择有效类型化绑定直接运行 | 既有本地流水线 Runner 或 JUnit/Allure 结果导入 |
| 关联策略 | 可选关联需求/测试点/自动化实现，拒绝矛盾归属 | 未打标签保持独立，不自动批量生成垃圾业务用例；仅对显式合法 `allure.label("case_key", ...)` 自动建立 `provenance=label` 映射；改名通过显式 `alias` 对账 |
| 结果与质量 | 共享 `TestRun / TestResult / Report / Defect` | 同一结果底座，重试保留每次尝试（`attempt_no`），逻辑汇总只计最终结果（`is_final=True`） |

## 2. 状态与覆盖率语义规范

- **执行生命周期（Job / Run）**：`queued` / `running` / `succeeded` / `failed` / `cancelled` / `timed_out` / `incomplete`（基础设施状态与业务判定分离；存在未执行或不支持目标时绝不记为 `passed`）。
- **测试结论（TestResult）**：`passed` / `failed` / `error` / `skipped` / `blocked` / `unexecuted` / `cancelled`。
- **业务用例派生状态**：由最新有效证据与 `coverage_role` 推导；`partial` 绑定通过仅得出 `partial_evidence`，绝不冒充完全通过。
- **四层分离覆盖口径**：设计关联覆盖、审核通过设计覆盖、执行覆盖、验证通过覆盖；分母为 0 时返回 `N/A`，排除已删除/归档用例。

## 3. 导航与信息架构契约

| 一级分区 | 路由与职责边界 |
| --- | --- |
| AI 工作台 | 对话（`/workspace/ai/new`）、协作工作台、我的任务、待处理审批；知识检索默认自动并移入检索设置（自动/指定/关闭） |
| 测试资产 | 需求与测试点、测试用例库（左侧「目录 / 执行集」双标签）、接口管理、业务场景 |
| 自动化测试 | 接口测试、Web UI 自动化、自动化脚本、安全测试（各专业编辑器保留在各自页面；不虚构不存在的移动端/性能执行器） |
| 测试工具与资源 | 数据工厂、Mock 服务、知识库 |
| 执行与质量 | 本地流水线（清单 + 单 ID 详情）、执行记录（执行历史 + 代码自动化资产）、缺陷管理、测试报告（**无测试计划菜单**） |
| 系统管理后台 | 平台运营概览（真实 ECharts 趋势/分布、模型累计用量与可测量运行健康）、组织/项目/用户/权限/AI 能力中心/系统配置（**无审计日志菜单与页面**） |
