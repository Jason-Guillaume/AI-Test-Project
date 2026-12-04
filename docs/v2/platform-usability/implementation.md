# 全平台可用性、功能完整性与交互兼容性实施说明（U0–U7）

- **工作分支**：`feature/platform-usability-completeness`
- **基线提交**：`feature/rag-ecosystem-integration @ 702551f98e3722e78aea4f1142ce28f0167d9db2`（上游祖先 `rebuild/v2 @ 7f95a1c`）
- **数据库迁移变更**：无新增或修改 Alembic 迁移脚本（全量复核现有 14 步迁移链升降级回环）
- **架构红线遵守情况**：零引入 LangGraph、零 AI/ASR 评测能力、纯本地流水线执行、零外部 CI 接入、零复制不合规许可证源码、保持 Allure 认证缓存关闭策略不变。

---

## 阶段实施总览

| 阶段 | 提交摘要 | 核心交付内容 |
| --- | --- | --- |
| **U0** | `611f49f` | 冻结全仓前后端缺口基线 [capability-gap-matrix.md](./capability-gap-matrix.md)，在隔离测试库采集 5 张改造前截图。 |
| **U1** | `e365029` | 彻底移除独立审计日志菜单、路由、页面及 `GET /api/v1/audit-logs` 接口；旧 `/admin/audit-logs*` 重定向至 `/admin/overview` 并提示；保留内部 `audit_logs` 表与全部 `record_audit` 脱敏落库；管理概览替换为真实组织/项目/用户统计与 `/healthz`/`/readyz` 探针。 |
| **U2** | `d6c1492` | 建立统一文件导入导出体系：共享 `FileDropQueue` 与 `fileDownload.ts`；接口导入升级为 4 步向导（拖拽/多文件/粘贴、默认 `skip` 安全策略、预览零写入、防漂移 `preview_fingerprint` 409 校验、畸形 cURL 400、5MB/1000 条边界与脱敏 OpenAPI 导出）；测试用例建立原生双表无损 XLSX（`Cases`/`Steps`/`Meta`，公式注入纯文本防护，无 `<f>` 标签）、可选工作表、范围统计与模板下载；知识库与 Web UI 接入统一拖拽上传。 |
| **U3** | `5671364` | 消除硬编码 100/50 条列表上限：接口列表改为真 SQL `COUNT`+`OFFSET/LIMIT`+JSONB 标签过滤与确定性排序；接口目录树单次 `GROUP BY` 计数与循环引用拦截；用例新增 `include_descendants` 与 `archived_only` 修复回收站被活跃用例挤出问题；前端新增 `RemoteResourceSelect` 并改造测试用例、接口管理、缺陷、测试报告、回收站、测试计划、用户/组织/项目管理为真服务端分页、嵌套树与跨页批量操作。 |
| **U4** | `9f6b878` | 补齐核心与工具模块生命周期闭环：业务场景支持原地保存（`expected_version` 409 乐观锁）、另存副本、删除、版本历史、Undo/Redo、Kahn 拓扑 DAG 校验与远端接口检索；用例详情抽屉支持脏关闭拦截与 409 保留草稿恢复；需求与测试点补齐编辑/删除与分页；缺陷补齐内联编辑与外部反馈审核回写抽屉；Mock、安全扫描（发现一键转缺陷）、数据工厂、Web UI、脚本工作区（脏标签拦截/上传/下载）、步骤键盘排序及测试计划环境选择全面闭环。 |
| **U5 & U6** | `f7d55c1` | 接口调试工作台升级为可视化 `KeyValueEditor`（表格/JSON 双视图、批量粘贴、环境变量快捷插入）、结构化 Auth（支持绑定加密凭据库）与 Body 编辑器、草稿态标注与「保存并发送」无阻塞调试、默认脱敏 cURL 复制及分标签响应面板；本地流水线登记仓库弹窗内置「新建并绑定项目凭据」一站式能力（复用 `projects/credentials`，不动流水线运行时/定时/历史 URL）；清理过时 AntD 属性并修复嵌套表单 ID 冲突。 |
| **U7** | 本次提交 | 新增后端契约/安全/规模测试 `test_platform_usability_contracts.py` 与 Playwright 实浏览器 E2E `platform-usability.spec.ts`（UX-01~UX-10）；修复 `GET /apis/export` 被 `{api_id}` 遮蔽的路由顺序缺陷；完成全量 10 项质量门禁、前端生产构建、8 张改造后对比截图与完整交付文档包。 |

---

## 关键模块架构边界与文件清单

### 后端核心改动
- `backend/app/modules/system/router.py`、`schemas.py`、`projects/services/overview_service.py`：下线 `/api/v1/audit-logs`，管理概览输出真实聚合计数。
- `backend/app/modules/api_testing/`：`router.py`（静态 `/apis/export` 置于 `{api_id}` 之前）、`schemas.py`、`curl_parser.py`、`import_service.py`、`asset_service.py`、`collection_batch_service.py`。
- `backend/app/modules/test_management/`：`services/native_workbook.py`、`services/import_validation_helpers.py`、`services/import_parser_service.py`、`services/import_confirm_service.py`、`services/export_service.py`、`services/case_service.py`、`services/scenario_service.py`、`schemas/scenarios.py`、`routers/cases.py`。
- `backend/app/modules/defects/`：`defect_service.py`、`io_service.py`、`router.py`。

### 前端共享与领域改动
- 共享基建：`frontend/src/shared/lib/fileDownload.ts`、`shared/components/FileDropQueue.tsx`、`shared/components/RemoteResourceSelect.tsx`、`shared/components/KeyValueEditor.tsx`、`shared/components/SortableStepsEditor.tsx`。
- 管理后台：`AdminLayout.tsx`、`adminRoutes.tsx`、`AdminOverviewPage.tsx`、`UsersManagementPage.tsx`、`OrganizationsManagementPage.tsx`、`ProjectsManagementPage.tsx`、`OrgMembersDrawer.tsx`。
- 测试资产与场景：`TestAssetsPage.tsx`、`TestCaseTablePanel.tsx`、`TestCaseImportModal.tsx`、`TestCaseExportModal.tsx`、`TestCaseDetailDrawer.tsx`、`TestRequirementsPanel.tsx`、`TestPlansPage.tsx`、`ScenariosPage.tsx`、`ScenarioFlowCanvas.tsx`、`ScenarioNodeInspector.tsx`、`scenarioDag.ts`。
- 接口测试与目录治理：`ApiTestingPage.tsx`、`ApiManagementPage.tsx`、`ApiDirectorySidebar.tsx`、`ApiImportModal.tsx`、`ApiRequestWorkbench.tsx`、`ApiAuthBodyPanel.tsx`、`ApiResponsePanel.tsx`。
- 缺陷、报告、回收站、流水线与工具：`DefectsPage.tsx`、`DefectDetailDrawer.tsx`、`DefectSharesTable.tsx`、`ReportsPage.tsx`、`RecycleBinPage.tsx`、`LocalPipelinesPage.tsx`、`PipelineCreateModal.tsx`、`QuickCredentialModal.tsx`、`ScriptWorkspacePage.tsx`、`KnowledgeUploadModal.tsx`、`MockServicePage.tsx`、`SecurityTestingPage.tsx`、`DataFactoryPage.tsx`、`WebTestingPage.tsx`。
