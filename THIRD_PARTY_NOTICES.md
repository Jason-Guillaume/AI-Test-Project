# Third-Party Notices and Licenses

本项目（AI-Test-Project V2）在合规审查许可证的前提下，复用或集成了以下开源项目的源码模式、SDK、独立 CLI 或可选本地服务。

> **合规红线**：任何 AGPL、GPL、Commons Clause（非商业限制条款）或无明确许可证的项目，均**禁止复制源码**，仅可作为产品需求或交互设计参考。严禁引入 `langgraph*`、`jiwer`、`funasr` 及外部 CI 平台 SDK。

---

## 1. 源码模式复用项目（`SOURCE_REUSE`）

### 1.1 TestJam (`jamofer/testjam`)
- **仓库地址**：https://github.com/jamofer/testjam
- **审查固定提交**：`c23f6767d9577e2fad0050bfef88cd54b1cd69cc`（v1.1.2）
- **许可证**：MIT License (`Copyright (c) 2019 Javier Moragón`)
- **复用范围**：出站 HTTP DNS Pinning SSRF 防护传输层（`outbound_http.py`）、Fernet 凭据加密（`crypto.py`）、CSV 用例导入解析（`import_confirm_service.py`）、缺陷编号与活动流模式、`defusedxml` JUnit XML 导入模式。

### 1.2 FastAPI Full Stack Template (`fastapi/full-stack-fastapi-template`)
- **仓库地址**：https://github.com/fastapi/full-stack-fastapi-template
- **审查固定提交**：`f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd`
- **许可证**：MIT License (`Copyright (c) 2019 Sebastián Ramírez`)
- **复用范围**：`pydantic-settings` 配置安全校验、容器启动迁移检查与 pytest 测试夹具组织范式（未引入 SQLModel 与其前端模板）。

---

## 2. 已集成 SDK 与依赖库（`SDK_INTEGRATION`）

| 组件 | 许可证 | 用途 |
| --- | --- | --- |
| FastAPI / Starlette / Pydantic v2 / SQLAlchemy 2.x / Alembic | MIT / BSD | 后端模块化单体 Web、ORM、校验与数据库迁移 |
| Pydantic AI (`pydantic-ai-slim[openai,anthropic]`) | MIT | 唯一 Agent Runtime SDK（替代 LangGraph） |
| MCP Python SDK (`mcp`) | MIT | MCP 协议客户端接入与工具治理 |
| RQ (`rq`) & Redis (`redis`) | BSD-2-Clause / MIT | 正式环境异步任务队列 |
| APScheduler & croniter | MIT | 单实例受控 Cron 定时调度 |
| HTTPX & Schemathesis & Hypothesis | BSD / MIT / MPL-2.0 | HTTP 执行与 OpenAPI 契约测试 |
| Faker & Polyfactory | MIT | 测试数据工厂动态数据生成 |
| Playwright Python | Apache-2.0 | 受控 Web UI 自动化与 E2E 回归 |
| pgvector & pgvector-python | PostgreSQL / MIT | PostgreSQL 原生向量存储与 HNSW 索引 |
| jieba / pypdf / python-docx / openpyxl / PyYAML | MIT / BSD-3-Clause | 中文分词与多格式文档解析 |
| defusedxml | PSF-2.0 | 防 XXE 安全 XML 解析 |
| OpenTelemetry / Langfuse | Apache-2.0 / MIT | Agent 调用追踪与可观测（按需启用） |
| Ruff & Import Linter | MIT / BSD-2-Clause | 本地 Python 静态检查、复杂度与架构边界门禁 |
| React 18 / Ant Design 5 / ProComponents / React Flow / Monaco Editor / TanStack Query / ECharts / openapi-typescript | MIT / Apache-2.0 | 前端双空间工作台、可视化编排与类型安全契约 |
| [Ant Design X 1.5.0](https://github.com/ant-design/x/blob/1.5.0/LICENSE) | MIT | Agent 对话气泡与消息滚动 |
| [react-resizable-panels 2.1.9](https://github.com/bvaughn/react-resizable-panels/blob/2.1.9/LICENSE.md) | MIT | 业务工作区可调整分栏 |


---

## 3. 独立 CLI 与可选本地专业服务（`CLI_INTEGRATION` / `SERVICE_INTEGRATION`）

| 组件 | 方式 | 许可证 | 说明 |
| --- | --- | --- | --- |
| Git CLI | `CLI_INTEGRATION` | GPL-2.0（独立进程调用，非源码链接） | 本地项目工作区状态与分支检查 |
| Allure 2 CLI | `CLI_INTEGRATION` | Apache-2.0 | 真实 Allure 报告生成（未安装时明确返回不可用，禁止伪造 HTML） |
| WireMock | `SERVICE_INTEGRATION` | Apache-2.0 | `docker-compose.v2.yml` 可选 `mock` profile |
| OWASP ZAP | `SERVICE_INTEGRATION` | Apache-2.0 | `docker-compose.v2.yml` 可选 `security` profile |

---

## 4. 仅作产品/设计参考（严禁复制源码）

- ARTEX (`AGPL-3.0`)、Plane (`AGPL-3.0`)、MeterSphere (`GPLv3`)、OpenProject (`GPL-3.0`)、TestHub (`GPL-3.0`)、Thorotest (`Commons Clause`)、HttpRunner (`Go` 栈)、Bruno（仅参考数据结构概念）。
