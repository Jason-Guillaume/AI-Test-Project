# F3 — Web UI 自动化资产管理验收报告（Web Assets Acceptance）

## 1. 完整接入范围

- **API 层**：`frontend/src/domains/web-testing/api/webTestingApi.ts` 完整封装全部 13 个 `web-assets` 与 `web-testing/runs` 端点（复用 OpenAPI 生成类型 `Schemas['WebUiAssetOut']` 等）。
- **页面与组件**：
  - `WebTestingPage.tsx`：默认主 Tab 切换为「UI 自动化资产」，告别仅靠组件本地 `stepsJson` 临时状态管理步骤。
  - `WebAssetsTab.tsx`：服务端分页、关键字搜索、已归档筛选、新建/编辑、复制（clone）、归档/恢复（archive/restore）、直接加载执行、用例关联与执行历史抽屉。
  - `WebAssetEditorModal.tsx`：持久化保存名称、描述/分类说明、起始 URL、关联页面对象（`page_object_ids`）、加密认证态（`auth_profile_id`）及步骤数组，更新时携带 `expected_version` 乐观锁防并发覆盖。
  - `WebStepsEditor.tsx`：对齐后端 `WebStepSpec` 字段（`navigate/screenshot -> value`，交互/断言动作 `-> selector`），支持从已关联页面对象快速选用定位器。
  - `WebAssetLinksAndRunsDrawer.tsx`：支持查看引用影响（`references`）、绑定/解绑业务测试用例（`links`）、服务端分页查看执行历史与截图/Trace/日志产物下载链接（`/api/v1/projects/{pid}/artifacts/{aid}/download`）。
  - `WebRunnerTab.tsx`：支持选择已保存 UI 资产（`asset_id`）、项目运行环境（`environment_id`）、数据模板（`/data-templates`）、Trace 开关，并支持「保存更新资产 / 存为持久资产」，执行统一走 `POST /web-testing/execute` 进入现有 `TestRun + Artifact` 证据体系。

## 2. 验证结果

| 验证项 | 测试来源 | 结果 |
| --- | --- | --- |
| 后端 CRUD / 乐观锁 / 克隆 / 归档恢复 / 用例绑定 / 执行历史 | `backend/tests/web_testing/test_e5_web_assets.py` | PASS（2/2，14.40s） |
| 浏览器端新建资产 → 刷新持久化读取 → 重新编辑保存 → 关联业务用例 | `frontend/e2e/remediation-acceptance.spec.ts` Chromium 实测 | PASS（`POST /web-assets` 201、`PATCH /web-assets/{id}` 200、`POST /links` 201，截图 `screenshots/04-web-ui-assets-crud-and-case-link.png`） |
