# 定时 CI 与 Allure 报告交付开源复用与依赖台账

> 本轮交付**零新增第三方 Python/Node 违禁依赖**，全部复用仓库既有合规依赖并固定 Allure 2 CLI 镜像版本。

| 组件 / 能力 | 版本 | 许可证 | 复用路径 / 用途 |
| --- | --- | --- | --- |
| **APScheduler** | `3.11.3`（约束 `>=3.10.4,<4.0`） | MIT | `backend/app/modules/automation/scheduler.py`、`backend/app/workers/scheduler_entry.py`（单主控时区感知 Cron 触发） |
| **croniter** | `>=2.0.0,<7.0` | MIT | `backend/app/modules/automation/scheduler.py`、`schedule_dispatcher.py`（5 段 Cron 校验与未来触发预览） |
| **RQ / Redis** | `rq>=2.1.0,<4.0` / `redis>=5.2.0,<6.0` | BSD-2-Clause / MIT | `backend/app/workers/scheduler_entry.py`、`backend/app/modules/execution/`（持久化队列与分布式主锁） |
| **pytest** | `9.1.1`（约束 `>=8.3.0,<10.0`） | MIT | `backend/app/modules/automation/step_executor.py`（真实 API 回归执行与 JUnit 输出） |
| **allure-pytest** | `2.16.2`（约束 `>=2.13.5,<3.0`） | Apache-2.0 | 产出真实 `*-result.json` 与附件 |
| **Allure 2 CLI** | 本机 `2.46.2` / 镜像固定 `2.32.2` | Apache-2.0 | `backend/app/modules/automation/allure_publisher.py`、`backend/Dockerfile`（静态 HTML 报告与历史趋势生成） |
| **defusedxml** | `>=0.7.1,<1.0` | PSF-2.0 | `backend/app/modules/automation/reporters.py`（防 XXE 的安全 JUnit XML 解析） |
| **React Flow (`@xyflow/react`)** | `^13.0.3` | MIT | `frontend/src/domains/pipelines/components/PipelineDagEditor.tsx`（复用既有 DAG 编排） |
| **Ant Design 5 / TanStack React Query** | `5.21.6` / `^5.59.16` | MIT | `frontend/src/domains/pipelines/`、`frontend/src/domains/reports/`（统一工作台与状态管理） |
| **ECharts** | `^6.1.0` | Apache-2.0 | `frontend/src/domains/reports/pages/ReportsPage.tsx`（复用既有趋势图） |
| **Playwright** | `^1.64.0` | Apache-2.0 | 前端端到端验收测试框架 |
| **Nginx** | 复用服务器既有版本 | BSD-2-Clause | 复用既有平台域名反向代理与 HTTPS 终结（见 `deployment-runbook.md`） |

## 合规核查
- 严禁依赖核查：未引入 `langgraph*`、`jiwer`、`funasr` 或任何外部 CI（Jenkins/Dagu/云效）SDK。
- 许可证核查：全部为 MIT / BSD / Apache-2.0 / PSF-2.0，无 AGPL/GPL/Commons Clause 风险。
