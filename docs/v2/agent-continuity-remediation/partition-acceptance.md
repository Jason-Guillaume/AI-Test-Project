# F2 — 资源清单与分片管理验收报告（Partition Acceptance）

## 1. 前端接入与防截断整改

- **新增模块**：
  - `frontend/src/domains/agent-workbench/api/contextManifestApi.ts`
  - `frontend/src/domains/agent-workbench/components/ContextScopePreviewBar.tsx`
  - `frontend/src/domains/agent-workbench/components/TaskPartitionsPanel.tsx`
- **集成位置**：
  - `ContextPickerPopover.tsx`：复用 `ApiCollectionTree`（支持整目录及子目录递归选择与单条排除），实时调用 `POST /superagent/context/preview` 展示真实命中数量、预计分片数、拒绝/过期/排除统计，并提供「查看资源清单」弹窗调用 `POST /superagent/context/details` 分页浏览完整资产。
  - `WorkbenchRightPane.tsx`：新增「分片与覆盖」Tab，展示覆盖率进度条、总资产/分片数/已处理/失败/运行中/等待中统计、未覆盖警示（`incomplete_coverage` 显式阻断误报完成）、分片列表（保留已成功分片的产物跳转链接）、逐资产处理账本（按状态筛选 + 服务端分页）以及单分片/批量「仅重试失败分片」操作。
  - `TaskContextAndTraceTabs.tsx`：修正超限提示文案，明确引导至 Manifest 分片账本而非静默截断。

## 2. 大规模与功能验证结果

| 验证项 | 规模 / 场景 | 测试来源 | 结果 |
| --- | --- | --- | --- |
| 大规模清单与确定性分片 | **300 个嵌套目录接口 + 2,000 条测试用例**（总计 2,300 有效资产，含排除/软删/归档/跨项目/过期版本） | `backend/tests/agents/test_context_scope_e1.py`（受控模型桩） | PASS（4/4，13.09s；`matched=2300`，100% 分片覆盖零截断） |
| 失败分片定向重试 | 2 分片（`part-1` 成功含产物、`part-2` 失败）点击「仅重试失败分片」 | `frontend/e2e/remediation-acceptance.spec.ts` Chromium 实测 | PASS（返回 `retried_partition_ids: ["part-2"]`, `preserved_partition_ids: ["part-1"]`，截图 `screenshots/03-task-partitions-and-retry-failed.png`） |
| 目录选择与清单明细弹窗 | 选择完整接口目录 → `POST /context/preview` → 打开「查看资源清单」调用 `POST /context/details` | Chromium 实测 | PASS（截图 `screenshots/02-context-directory-preview-and-manifest.png`） |

> 注：300 接口 + 2,000 用例规模测试使用受控模型测试桩，**未标记为真实外部模型供应商验收通过**；真实模型验收需在目标部署环境按调用预算单独执行。
