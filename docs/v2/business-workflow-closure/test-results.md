# 全平台测试验收结果与证据台账（A01–A10）

## 1. A01–A10 强制验收门禁矩阵

> 裁决标准严格采用：`PASS` / `FAIL` / `BLOCKED` / `NOT TESTED` / `NOT APPLICABLE`。本地受控验证与真实服务器验收明确区分，不以本地结果冒充线上实测。

| 门禁 ID | 验证项 | 本地状态 | 实测命令与证据 |
| --- | --- | --- | --- |
| **A01** | 测试计划下线：依赖清点、API/Agent 工具移除、旧历史只读保留、迁移回滚对账 | **PASS** | `pytest backend/tests/test_case_runs_and_execution_sets.py::test_test_plans_are_retired`（404 路由 + OpenAPI 无 `test-plans` + `PLATFORM_TOOLS` 无 `execute_test_plan`）；`pytest backend/tests/test_workflow_closure_export_and_mapping.py::test_legacy_test_plan_export_script_readonly_snapshot`；独立库 `pg_dump` (507,844 B) + `upgrade head` + `downgrade` + `re-upgrade` + `pg_restore` 3 组 SHA-256 校验和 100% 一致；Chromium 实测 `/workspace/test-plans` 重定向至 `/workspace/test-cases` 且侧栏零「测试计划」菜单 |
| **A02** | RAG 知识库授权：空交集拒绝、部分重叠、越权显式选择、关闭检索、直接工具越权拦截、寒暄零 Embedding/Rerank、真实业务检索带引用 | **PASS**（本地受控模型服务） / **NOT TESTED**（真实外部模型供应商） | `pytest backend/tests/test_agent_knowledge_scope.py`（4 passed：含 `ControlledModelServer` 实测寒暄 `embed_call_texts == []` 且 `rerank_calls == 0`、空交集返回 `denied` 零调用、直接工具调用越权抛 `AppError`）；Chromium 截图 `screenshots/11-agent-context-picker-and-rag-settings.png` |
| **A03** | 需求 → 测试点 → 用例 & 需求直连用例；反查、矛盾归属拦截、版本变更、覆盖率、原生 XLSX 便携业务键导入映射 | **PASS** | `pytest backend/tests/test_case_runs_and_execution_sets.py::test_traceability_is_optional_but_consistent`；`pytest backend/tests/test_workflow_closure_export_and_mapping.py::test_native_xlsx_portable_requirement_and_point_mapping`（跨项目便携键映射、缺失测试点显式 `warnings`、审批态强制重置 `draft`）；截图 `screenshots/01-traceability-requirements-points.png`、`03-case-shared-editor-create.png` |
| **A04** | 手工实际结果逐步登记 + 失败关联提缺陷；目录/执行集多归属复用不复制；无计划直接运行；未执行禁止判通过 | **PASS** | `pytest backend/tests/test_case_runs_and_execution_sets.py`（`test_execution_sets_reference_without_copying`、`test_manual_run_records_steps_and_never_passes_unexecuted`）；截图 `screenshots/02-case-library-directory-and-sets.png`、`05-case-manual-run-and-result.png` |
| **A05** | 类型化执行绑定与权限矩阵；真实 API/场景执行；多用例共享目标去重防重复调用；有界并行重叠时间戳；不支持类型保持未执行 | **PASS** | `pytest backend/tests/test_case_runs_and_execution_sets.py`（去重执行、有界并行重叠时间戳、不支持类型保持 `unexecuted` 且运行状态为 `incomplete`）；截图 `screenshots/04-case-detail-execution-links.png` |
| **A06** | 2,000 逻辑测试代码优先导入（含重试与参数化）、幂等重放、改名对账、显式 `case_key` 多对多映射、4 层覆盖口径分离 | **PASS** | `pytest backend/tests/test_code_first_ingestion.py`（2,000 逻辑测试 / 2,200 尝试一次导入通过、重放 `deduplicated=True` 不重复建资产/运行、改名 `alias` 迁移绑定、部分覆盖判 `partial_evidence`）；截图 `screenshots/06-code-first-execution-history-and-assets.png` |
| **A07** | 3+ 条流水线清单汇总、按单 ID 隔离详情与运行历史、归档/恢复/复制为禁用草稿、归档后拒绝触发与编辑 | **PASS**（本地） / **NOT TESTED**（真实服务器定时调度与飞书推送） | `pytest backend/tests/test_pipeline_lifecycle.py`；Chromium 实测 3 条流水线（已发布定时 / 草稿从未运行 / 已归档）、切换归档开关、进入 `/workspace/pipelines/:id`；截图 `screenshots/07-pipeline-inventory-list.png`、`08-pipeline-single-id-detail.png` |
| **A08** | 管理后台真实图表与数据库事实对账、管理员权限校验、未知健康不伪装 0、旧审计路由重定向、运行镜像 SHA 漂移核查 | **PASS** | `pytest backend/tests/test_platform_dashboard.py`；Chromium 实测 `/admin/audit-logs` 重定向 `/admin/overview`、零审计菜单、ECharts 按日柱状图与状态分布与 DB 样本 100% 吻合；定位运行容器为 `2026-12-03` 漂移镜像；截图 `screenshots/09-admin-platform-dashboard-charts.png`、`10-admin-audit-redirect-verified.png` |
| **A09** | 主页面交互、105 条用例分页、浅色/深色主题、1024px–1440px 响应式布局、零控制台报错与零 5xx；跨浏览器兼容性 | **PASS**（Chromium 156, 1024px & 1440px, 浅/深色） / **NOT TESTED**（Firefox、WebKit 本地未安装浏览器二进制） | Chromium 156.0.8078.4 实测 `CONSOLE_ERRORS=[]`, `HTTP_5XX_ERRORS=[]`，12 张实景截图全部人工复检，并当场修复 `ExecutionSetsPanel` 侧栏竖排问题；截图 `screenshots/12-responsive-1024-dark-theme.png` |
| **A10** | 全量本地工程质量门禁（10 项）、OpenAPI/TS/ESLint/Vite Build、Alembic 升降级/空库初始化/备份恢复、全量后端 141 项回归；服务器真实供应商/Codeup/飞书 | **PASS**（本地全量 10 项） / **NOT TESTED**（真实外部服务器验收） | `scripts/quality_gate.py --fast` 8/8 通过；Alembic 升降级/空库初始化 + `pg_dump`/`pg_restore` 通过；全量后端 pytest 141/141 通过（首轮 139 passed + 同步更新 `fd140be` 遗留 2 条旧配额断言后复测 4/4 passed）；`vite build` 0.87s 零错误 |

## 2. 实景截图索引（`docs/v2/business-workflow-closure/screenshots/`）

1. `01-traceability-requirements-points.png` — 需求与测试点追溯、覆盖状态与已关联用例卡片
2. `02-case-library-directory-and-sets.png` — 用例库左侧「执行集」标签（含子目录 105 条 & 冒烟 2 条复用不复制）与分页表格
3. `03-case-shared-editor-create.png` — 新建/编辑共用完整用例编辑器抽屉
4. `04-case-detail-execution-links.png` — 用例详情「执行绑定」标签（`api_definition` + `scenario` + 代码优先 `automation_test`）
5. `05-case-manual-run-and-result.png` — 用例直接运行详情抽屉（通过/失败/未执行、手工登记与一键创建缺陷入口）
6. `06-code-first-execution-history-and-assets.png` — 执行记录页「代码自动化资产」标签（参数化身份、显式映射 vs 独立资产、标记改名）
7. `07-pipeline-inventory-list.png` — 本地流水线服务端分页清单（真实 5 项汇总、3 条流水线、状态/定时/归档筛选）
8. `08-pipeline-single-id-detail.png` — URL 驱动单 ID 流水线详情页（`/workspace/pipelines/:id`、当前/已发布版本、复制/归档、按 ID 过滤运行历史）
9. `09-admin-platform-dashboard-charts.png` — 平台运营概览完整页（真实 ECharts 按日执行量、状态分布、模型累计 Token 表、可测量运行健康）
10. `10-admin-audit-redirect-verified.png` — 访问 `/admin/audit-logs` 重定向至 `/admin/overview` 并显示下线提示，侧栏无审计入口
11. `11-agent-context-picker-and-rag-settings.png` — AI 工作台上下文资产选择器与知识检索设置入口
12. `12-responsive-1024-dark-theme.png` — 1024×768 视口下深色主题管理看板与深色 ECharts 渲染效果
