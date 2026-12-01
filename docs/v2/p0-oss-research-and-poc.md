# P0 开源源码调研与 PoC 实测报告

> 所有结论均基于实际浅克隆源码审查（位于隔离工作区，未污染仓库）与独立虚拟环境（Python 3.14.5）真实运行测试得出，绝不凭 README 做选型决策。

## 1. 候选开源仓库源码与许可证实审汇总

| 领域 | 仓库 | 审查固定 Commit | 实际 LICENSE 文件 | 主技术栈 | 实审结论 |
| --- | --- | --- | --- | --- | --- |
| 基础工程 | `fastapi/full-stack-fastapi-template` | `f8c6c147` (2026-11-26) | **MIT** | FastAPI + SQLModel | **采用规范 (`SOURCE_REUSE`)**：复用配置安全校验、Docker Compose 与 pytest 组织；**不引入 SQLModel 与其前端模板** |
| 测试管理（首选） | `jamofer/testjam` | `c23f6767` (2026-11-18) | **MIT** | FastAPI + SQLAlchemy 2 + Alembic + PG + Redis + pytest（Python ≥3.14） | **核心采用 (`SOURCE_REUSE`)**：40 张表、112 个测试文件、含 DNS Pinning SSRF 防护与 JUnit 导入；需补充 `Organization` 隔离并裁减冗余表；**舍弃其 JS/JSX 前端** |
| 测试管理（备选） | `ecamuto/thorotest` | `f388bded` (2026-11-17) | **Commons Clause v1.0** | Python + Alembic | **禁止源码复用**：存在非商业限制条款，仅作产品设计参考 |
| 测试管理（备选） | `chenjigang4167/testhub_platform` | `d75025e0` (2026-11-12) | **GNU GPL-3.0** | Python (Django) | **禁止源码复用**：强传染性 GPL 许可 + Django 栈冲突，仅作参考 |
| 测试管理（备选） | `metersphere/metersphere` | GitHub 主线 (2026-11-30) | **GPLv3 / 商业双许可** | Java | **禁止源码复用**：许可与技术栈均冲突，仅作产品设计参考 |
| 接口自动化 | `schemathesis/schemathesis` | `eacbee42` (2026-12-01) | **MIT** | Python SDK | **选为唯一接口执行核心 (`SDK_INTEGRATION`)**：原生 Python，与 `httpx` + `GuardedTransport` 无缝整合 |
| 接口自动化 | `httprunner/httprunner` | `47996ed2` (2025-08-18) | Apache-2.0 | **Go** (`go.mod`，无 `pyproject.toml`) | **不采用**：已全面转向 Go 实现，引入将形成跨语言子进程与独立协议 |
| 接口自动化 | `usebruno/bruno` | `80313f8f` (2026-12-01) | **MIT** | Node.js / Electron | **仅参考 Schema**：参考 `bruno-schema` / `bruno-converters` 数据模型设计，不将 `bruno-cli` 作为第二套接口执行器 |
| 数据工厂 | `GeniusQA/GeniusQA` | `4e036857` (2026-11-11) | **MIT** | Python（`Ntesterc_data_factory/tools/` 7 个工具文件） | **采用独立工具函数 (`SOURCE_REUSE`)**：全标准库+YAML、无 `eval/exec/subprocess`；复用时将 XML 解析替换为 `defusedxml` 并移除本地文件读方法 |
| 数据工厂 | `joke2k/faker` | PyPI `40.63.0` | **MIT** | Python SDK | **采用 (`SDK_INTEGRATION`)**：白名单方式提供假数据生成 |
| Agent SDK | `pydantic/pydantic-ai` | `8085ad74` (2026-11-30) | **MIT** | Python SDK (`pydantic-ai-slim`) | **选为唯一 Agent Runtime (`SDK_INTEGRATION`)**：零 LangGraph 依赖，原生支持强类型 `deps_type` 权限注入、工具调用、结构化输出 |
| Agent 工作台参考 | `RuoJi6/ARTEX` | `6bbeac58` (2026-11-27) | **GNU AGPL-3.0** | Go + Next.js | **禁止源码复用**：强传染性 AGPL + Go/Next.js 栈；仅作工作台/工具调用详情/审批卡片/模型管理交互参考 |

---

## 2. 隔离环境实测 PoC 记录

所有 PoC 均在隔离虚拟环境（`Python 3.14.5`，独立于旧项目 `backend/.venv` 与旧数据库）中执行，核心安装版本：
- `pydantic-ai-slim==2.77.0`（依赖树确认**无 `langgraph`、无 `langchain`**）
- `schemathesis==4.34.4`
- `Faker==40.63.0`
- `fastapi==0.165.0`、`SQLAlchemy==2.1.9`、`httpx==0.29.0`

### PoC 1：TestJam 后端核心业务测试套件实测
- **验证目标**：验证 `jamofer/testjam` 在 Python 3.14 环境下能否真实启动、建库并跑通认证、项目权限、测试用例、执行、缺陷、公开报告、SSRF 防护与 Webhook 核心业务。
- **执行命令**：
  ```bash
  UPLOAD_DIR="<tmp-uploads>" PYTHONPATH="<testjam>/backend" <poc-venv>/bin/python -m pytest \
    tests/test_auth.py tests/test_projects.py tests/test_cases.py \
    tests/test_executions.py tests/test_bugs.py tests/test_public_reports.py \
    tests/test_outbound_http.py tests/test_webhooks.py -q
  ```
- **实测结果**：**`199 passed, 0 failed`（耗时 13.10s）**。
- **发现的适配点**：
  1. `testjam/main.py` 默认 `UPLOAD_DIR=/app/uploads`，本地/容器化需通过配置项覆写为可写目录；
  2. `slowapi` 在 Python 3.14 下有 11 条 `asyncio.iscoroutinefunction` 弃用告警（不影响运行，后续在 V2 中评估直接使用 Redis 滑动窗口限流）；
  3. TestJam 无 `Organization` 一级租户表，P1 迁移时需在 `Project` 与成员关系上增加组织隔离。

### PoC 2：Pydantic AI（无 LangGraph）工具调用与权限拦截实测
- **验证目标**：确认环境中零 `langgraph` 依赖；验证 `pydantic-ai` 的 `deps_type` 上下文注入、工具权限/SSRF 拦截及强类型 Pydantic 结构化输出。
- **执行命令**：`<poc-venv>/bin/python <scratch>/p0_pocs/poc_pydantic_ai.py`
- **实测结果**：**通过（Exit 0）**
  - `langgraph_installed: False`
  - 成功触发 2 个工具调用（其中访问内网云元数据 `http://169.254.169.254/latest/meta-data` 被白名单策略拦截并返回 `DENIED:`）
  - 产出强类型结构化 `CaseDraft` JSON 对象并通过断言。

### PoC 3：Schemathesis OpenAPI 契约解析与执行实测
- **验证目标**：验证 `schemathesis` 4.x 在 Python 3.14 下解析 FastAPI OpenAPI 3.1 schema、构造请求并执行响应契约校验的能力。
- **执行命令**：`<poc-venv>/bin/python <scratch>/p0_pocs/poc_api_runner.py`
- **实测结果**：**通过（Exit 0）**
  - `schemathesis_version: 4.34.4`
  - `operations_discovered: 2`、`operations_executed_and_validated: 2`
  - **接口执行选型冻结**：确定以 **Python 原生 `httpx`（挂载 `GuardedTransport`）+ `Schemathesis` SDK** 为平台唯一接口自动化执行体系；不引入 `HttpRunner` 或 `bruno-cli` 作为第二套执行器。

### PoC 4：GeniusQA Data Factory 工具函数 + Faker 实测
- **验证目标**：验证 `GeniusQA/Ntesterc_data_factory/tools/` 7 个工具模块的安全扫描与直接导入执行，以及与 `Faker` 的组合使用。
- **安全扫描结果**：`grep -rnE '\b(eval|exec|subprocess|os\.system)\b'` 结果为 **CLEAN（0 命中）**。
- **执行命令**：`<poc-venv>/bin/python <scratch>/p0_pocs/poc_geniusqa_data_factory.py`
- **实测结果**：**通过（Exit 0）**，`Faker("zh_CN")` 与 `EncodingTools.base64_encode` 均正常返回预期结果。
