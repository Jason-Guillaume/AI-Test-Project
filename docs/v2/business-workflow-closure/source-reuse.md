# 成熟生态复用与开源合规台账

## 1. 原则与合规红线

- 严格遵守 `AGENTS.md` 与 `THIRD_PARTY_NOTICES.md`：
  - **禁止引入**：`langgraph*`、`jiwer`、`funasr`、外部 CI 平台（Jenkins/Dagu/云效）、独立第三方 RAG/CI 产品。
  - **许可证合规**：不复制任何 AGPL、GPL、Commons Clause 或无明确许可证的源码（如 ARTEX、TestHub、Thorotest、MeterSphere）。商业工具（TestRail、Testmo、Xray、Qase、Allure TestOps）仅作为产品信息架构与工作流设计参考，不拷贝任何源码。
- 本次 B0–B9 交付 **零新增第三方重量级依赖**，100% 复用仓库既有官方已安装依赖库与共享组件。

## 2. 实际复用已安装库与共享组件清单

| 领域 | 复用的已安装库 / 内部组件 | 许可证 | 使用场景与自定义适配说明 |
| --- | --- | --- | --- |
| Web / API / ORM | FastAPI、Pydantic v2、SQLAlchemy 2.x、Alembic、psycopg、PostgreSQL 16 + pgvector | MIT / BSD / PostgreSQL | 全平台统一 REST 契约、事务边界与可逆迁移链 |
| 异步执行与调度 | Redis + RQ (`rq_dispatcher` / `execution_engine`) | BSD | 复用既有 `Job / TestRun / TestResult` 执行协议，新增 `case_run` 处理器与有界并行线程池 |
| Agent Runtime | `pydantic-ai-slim` | MIT | 保持唯一 Agent 框架，集中服务端知识库授权范围与工具入参强制收敛 |
| 结果解析与交换格式 | `openpyxl`（只读流式 + 防公式注入）、`defusedxml`（防 XXE）、Python 标准库 `zipfile` / `hashlib` | MIT / PSF | 原生双表 XLSX 便携业务键扩展（`native_workbook.py`）、JUnit XML 与 Allure JSON 结果解析（`automation_result_parser.py`） |
| 前端基础框架与组件 | React 18、TypeScript strict、Vite 8、Ant Design 5、ProComponents、TanStack React Query、React Router 6、Axios | MIT | 复用 `PageHeader`、`SplitWorkspace`、`StatusTag`、`RemoteResourceSelect`、`SortableStepsEditor`、`CodeEditor` |
| 数据可视化与流程编排 | `echarts`（复用 `frontend/src/shared/components/EChartBox.tsx`）、`@xyflow/react` | Apache-2.0 / MIT | B8 平台运营看板每日执行量与状态分布图表复用 `EChartBox`；B7 流水线 DAG 编排复用 `@xyflow/react` |
| 测试与质量门禁 | `pytest`、`ruff`、`import-linter`、`eslint`、`openapi-typescript`、`playwright` | MIT / Apache-2.0 | 全本地 10 项质量门禁与真实 Chromium Playwright 验收 |

## 3. 设计参考（未复制源码）

- **TestRail / Testmo / Xray / Qase**：参考「目录分类 vs 可选执行集」「业务用例与可执行资产分离」「直接运行无需测试计划」以及 `case_key` 显式映射思路。
- **Allure Report / pytest / Playwright**：采用标准 Allure `fullName / historyId / labels / parameters` 与 JUnit `classname / name` 构造稳定逻辑身份，保留重试尝试（`attempt_no`）并与最终逻辑结果（`is_final`）分离。
- **DefectDojo / Bruno**：参考安全发现与业务用例分离、接口调试与显式保存分离的交互契约。
