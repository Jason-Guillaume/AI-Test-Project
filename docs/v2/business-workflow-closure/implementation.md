# 业务流程闭环（B0–B9）实施台账

## 1. 提交序列（基于 `rebuild/v2`，未合入 `main`）

| 顺序 | Commit SHA | 工作流 | 关键变更说明 |
| --- | --- | --- | --- |
| 1 | `70fcb9b` | B1 后端 | 修复 `allowed_knowledge_bases()` 空交集回退全库 P0 越权漏洞；直接工具调用强制收敛授权范围；寒暄跳过检索（零 Embedding/Rerank） |
| 2 | `f678706` | B1 前端 | `ContextPickerPopover` 改为服务端搜索分页并覆盖需求/测试点/用例/接口/场景/文档；知识检索移入设置（自动/指定/关闭） |
| 3 | `4bb0132` | B0, B2–B6 后端 | 下线测试计划路由/服务/Agent 工具；新增 `add_business_workflow_closure` 迁移；落地执行集、类型化执行绑定、无计划直接运行、手工逐步登记、去重执行与有界并行、代码优先 JUnit/Allure 导入与 4 层覆盖口径 |
| 4 | `294bfc8` | B7 后端 | 流水线清单服务端筛选分页与真实汇总接口（`/pipelines/inventory`）；新增归档、恢复、复制为禁用草稿接口，归档后拒绝触发与编辑 |
| 5 | `e71defb` | B8 后端 | 平台运营看板只读聚合接口（`/api/v1/admin/platform-dashboard`）：按日执行量、状态分布、模型配置累计用量、可测量运行健康（仅平台管理员） |
| 6 | `4770439` | B0, B2–B6 前端 | 删除 `TestPlansPage.tsx` 及菜单/订阅事件；`/workspace/test-plans` 重定向至用例库；落地执行集面板、共用新建/编辑抽屉、无计划运行预览/详情抽屉、手工登记弹窗、需求反查卡片 |
| 7 | `008a01e` | B0, B3, B5–B6 补齐 | 新增 `scripts/export_legacy_test_plans.py` 只读导出与映射预览；扩展原生 XLSX 便携业务键（`requirement_key`、`test_point_title`）与缺失关联显式告警；升级 `ExecutionRecordsPage` 挂载 `CaseRunDrawer` 与 `AutomationTestsPanel`；用例库透传「含子目录」开关；同步更新 2 条旧配额测试断言并补齐 OpenAPI 契约 |
| 8 | `ddf66b9` | B7 前端 | 落地 `PipelineInventoryView` / `PipelineInventoryTable` 服务端分页清单、归档/恢复/复制/启停定时操作，以及 URL 驱动单 ID 详情页（`/workspace/pipelines/:pipelineId`）与去状态分裂的 `PipelineDagEditor` |
| 9 | `2a1517a` | B8 前端 | 升级 `AdminOverviewPage` 对接 `/admin/platform-dashboard`，落地 `PlatformTrendCharts`（ECharts 按日趋势、状态分布、模型累计用量表）与 `PlatformHealthCard`（可测量健康与未知态显式区分） |
| 10 | `6ff23db` | UI 视觉修复 | 修复用例库左侧边栏 `ExecutionSetsPanel` 长中文标题被水平操作按钮挤压竖排的布局问题 |

## 2. 工程规模与规范遵守情况

- **代码规模门禁**：全部新增与修改文件严格遵守 `docs/coding-conventions.md`（Python 业务文件 <= 400 行、函数 <= 80 行、圈复杂度 <= 15；React 页面 <= 300 行、组件 <= 250 行、TS 服务 <= 300 行），零新增豁免项。
- **架构边界**：`import-linter` 3 项架构契约 0 违规；前后端 AST 循环依赖检查（后端 15 模块、前端 182 节点）0 循环。
- **既有资产保护**：2026-12-04 分层接口文档导入能力、Codeup Git 集成与加密凭据、飞书通道、Allure 2 报告链接、`audit_logs` 内部留痕表均完整保留，零破坏性变更。
