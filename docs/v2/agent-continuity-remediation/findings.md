# Server Acceptance Blocker Remediation — 根因盘点与整改结论（Findings）

- **基线仓库**：`https://github.com/Jason-Guillaume/AI-Test-Project.git`
- **专项分支**：`feature/v2-realtime-operational-excellence`
- **整改起点 SHA**：`9eae628f7090e8e15d87f085cebd9e5f43566267`

## 已确认阻塞项与根因清单

| 编号 | 阻塞项 | 根因定位 | 整改措施 | 状态 |
| --- | --- | --- | --- | --- |
| F0 | Alembic 迁移在 PostgreSQL `VARCHAR(32)` 版本表失败 | `create_web_ui_assets_and_data_bindings` 长 38 字符，超出 `alembic_version.version_num VARCHAR(32)` 上限；此前未成功应用至任何真实库 | 缩短为 27 字符唯一版本号 `add_web_assets_and_bindings`（保留 `down_revision="harden_execution_security"`），在 `scripts/gate_checks.py` 与 `scripts/quality_gate.py` 增加 `<=32` 长度、唯一性与单 head 门禁，新增 `backend/tests/test_alembic_revisions_and_upgrade.py` 实测 PostgreSQL `VARCHAR(32)` 历史升级/降级/再升级/空库初始化 | 已修复并验证 |
| F1 | Agent 断线恢复与历史活动未接入前端 | 前端未封装 `GET turns/{cid}/events/stream`、`GET conversations/{id}/events`、`GET turns/{cid}/events`；刷新/切回会话无法自动重连运行中轮次；历史会话不展示持久化 Tool/Skill/MCP/委派轨迹；`SuperAgentPanel` 漏传实时活动 props | 新增 `conversationReconnectApi.ts` 与 `useConversationTurnEvents.ts`，接入 `after_id`/`Last-Event-ID`/`cursor.expired`/`turn.snapshot` 与 `event_id` 去重，在 `ConversationMessageStream` 渲染历史活动时间线，补全 `SuperAgentPanel` 透传与中断恢复提示 | 已修复并验证 |
| F2 | 资源清单与分片管理前端未接入 | `ContextPickerPopover` 仅静态展示前端计数未调 `context/preview` 与 `context/details`；`WorkbenchRightPane` 缺少分片覆盖率与失败分片重试面板 | 新增 `contextManifestApi.ts`、`ContextScopePreviewBar.tsx`、`TaskPartitionsPanel.tsx`，接入真实服务端命中数/分片预估/分页清单明细/覆盖率进度/未覆盖警示/单分片与批量失败重试 | 已修复并验证 |
| F3 | Web UI 自动化资产管理页面缺失 | `WebTestingPage` 仅用本地 `stepsJson` 状态管理步骤，13 个 `web-assets` 后端接口前端零调用 | 完整封装 13 个 `web-assets` 与运行历史 API，新增 `WebAssetsTab`、`WebAssetEditorModal`、`WebAssetLinksAndRunsDrawer`，增强 `WebStepsEditor`（对齐后端字段 + 页面对象定位器快选）与 `WebRunnerTab`（资产/环境/数据模板/Trace/持久保存） | 已修复并验证 |
| F4 | E5～E6 8 项剩余前端入口缺口 | 数据工厂绑定、安全复测、流水线运行分页、Allure 版本分页、通知投递筛选、Supervisor 团队工具策略交集预览未接入；批量关联与导入存在未用旧方法与 400 摘要过期提示缺口 | 逐项补齐 API 封装、React 组件、页面入口与防误用清理（详见 `frontend-api-integration-matrix.md`） | 已修复并验证 |
| F5 | 缺乏真实浏览器端全旅程实测 | 上轮仅以 OpenAPI 生成类型代替浏览器实操 | 新增 `frontend/e2e/remediation-acceptance.spec.ts`，在真实后端 + Vite + PostgreSQL + Redis 上通过 Chromium 15 项全旅程验证并留存 7 张实测截图；实测中额外捕获并修复了 `/test-cases` 与 `/data-templates` 3 处前端路径偏差 | 已验证（Chromium 通过；Firefox/WebKit 差异已记录） |
