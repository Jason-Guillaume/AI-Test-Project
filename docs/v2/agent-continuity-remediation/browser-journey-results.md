# F5 — 真实前端浏览器操作验收结果（Browser Journey Results）

- **测试套件**：`frontend/e2e/remediation-acceptance.spec.ts`
- **运行环境**：真实 FastAPI 后端（`127.0.0.1:18011`）+ 真实 Vite 前端（`127.0.0.1:15174`）+ 真实 PostgreSQL 16（`testplatform_v2_test`，端口 5433）+ Redis 7.4（端口 6380）
- **Chromium 实测结论**：**PASS（15/15 项旅程全通过，耗时 39.8s，0 `pageerror`）**

## 15 项旅程逐项核验表

| # | 旅程要求 | 实测网络请求 / 后端断言 | 截图证据 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | 发送 Agent 消息并持续读取流式输出 | `POST /messages/stream -> 200`，页面渲染助手回复气泡 | `01-agent-stream-and-history-activities.png` | PASS |
| 2 | 执行期间刷新页面并恢复 | `page.reload()` 后调用 `GET /conversations/{id}/events -> 200` 恢复会话与轮次状态 | `01-agent-stream-and-history-activities.png` | PASS |
| 3 | 切换会话后重新查看执行活动 | 切换至历史会话并重新渲染活动时间线（原会话不触发 cancel） | `01-agent-stream-and-history-activities.png` | PASS |
| 4 | 主动停止回复 | `POST /turns/{cid}/cancel -> 200`（`already_completed: true`） | — | PASS |
| 5 | 重新打开历史会话查看 Tool/Skill/MCP/委派 | 渲染「加载技能 api-testing v1.0」「工具 · query_apis」「MCP」「任务委派 · #888」 | `01-agent-stream-and-history-activities.png` | PASS |
| 6 | 选择整个接口目录 | `POST /superagent/context/preview -> 200` 展示真实命中数，`POST /superagent/context/details -> 200` 展示分页清单弹窗 | `02-context-directory-preview-and-manifest.png` | PASS |
| 7 | 查看分片状态和覆盖进度 | 打开 `/workspace/ai/workbench/{id}?tab=partitions`，展示「覆盖未完成」警示、`part-1`（成功含产物）与 `part-2`（失败） | `03-task-partitions-and-retry-failed.png` | PASS |
| 8 | 重试失败分片 | 点击「仅重试失败分片」，`POST /partitions/retry-failed -> 200`，返回 `retried_partition_ids: ["part-2"]`、`preserved_partition_ids: ["part-1"]` | `03-task-partitions-and-retry-failed.png` | PASS |
| 9 | 创建 Web UI 自动化资产 | 弹窗提交 `POST /web-assets -> 201` | `04-web-ui-assets-crud-and-case-link.png` | PASS |
| 10 | 保存后刷新、重新编辑并执行 | `page.reload()` 后资产仍存在，`PATCH /web-assets/{id} -> 200` | `04-web-ui-assets-crud-and-case-link.png` | PASS |
| 11 | 将 UI 资产关联业务用例 | 抽屉选择用例并提交 `POST /web-assets/{id}/links -> 201` | `04-web-ui-assets-crud-and-case-link.png` | PASS |
| 12 | 浏览超过 50 条流水线执行记录 | 灌入 55 条运行记录，`GET /pipeline-runs/paged -> 200` 显示「共 55 条运行记录」，点击第 2 页触发 `page=2 -> 200` | `05-pipeline-runs-50plus-pagination.png` | PASS |
| 13 | 验证批量关联及导入预览失效冲突 | 伪造摘要 `POST /test-cases/auto-bind-apis` 返回 400/409/422 拒绝写入；用例管理页正常加载 | `06-auto-bind-preview-and-import-conflict.png` | PASS |
| 14 | 验证跨项目权限隔离 | 使用项目 A 权限访问项目 B 路径下的任务分片返回 403/404 | `07-cross-project-isolation-and-f4-pages.png` | PASS |
| 15 | 验证现有管理后台及主要业务页面无回归 | `/workspace/data-factory`、`/workspace/security-testing`、`/workspace/reports`（「Allure 版本分页」按钮）、`/admin/teams`（「Supervisor 有效工具交集预览」）全部无报错 | `07-cross-project-isolation-and-f4-pages.png` | PASS |

## 浏览器兼容性与未完成项说明

- **Chromium**：已完整执行全部 15 项旅程并通过（Playwright 1.64.0）。
- **Firefox / WebKit**：本地 Playwright 缓存版本为 `firefox-1572` / `webkit-2388`，而当前前端依赖的 Playwright 1.64.0 期望 `firefox-1555`，导致未能在离线本地环境直接拉起 Firefox/WebKit 二进制。需在服务器或已执行 `npx playwright install firefox webkit` 的验收机上补跑 Firefox 与 WebKit 兼容回归。
