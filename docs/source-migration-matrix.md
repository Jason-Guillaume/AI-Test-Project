# AI-Test-Project V2 源码迁移与实现方式矩阵（Source Migration Matrix）

> 本矩阵严格遵循总控规范 §6：每个 V2 功能模块必须明确归属 `SOURCE_REUSE`、`SDK_INTEGRATION`、`SERVICE_INTEGRATION` 或 `CUSTOM_REQUIRED` 四类之一；所有 `SOURCE_REUSE` 项目均已完成真实源码克隆、固定提交核验、许可证审查与核心 PoC 验证。

## 实现方式定义

- **`SOURCE_REUSE`**：合法复用 MIT/Apache-2.0 等宽松许可开源项目的实际源码。
- **`SDK_INTEGRATION`**：通过 Python/npm 包管理直接集成成熟 SDK 或库。
- **`SERVICE_INTEGRATION`**：通过 HTTP/MCP/CLI 协议集成外部独立服务或执行器。
- **`CUSTOM_REQUIRED`**：无合适成熟开源方案，按最小化原则自研并复用统一内核。

---

## 1. 全平台功能迁移总表

| 阶段 | V2 模块 / 功能 | 实现方式 | 来源仓库 / 组件 | 固定 Commit / 版本 | 许可证 | 复用 / 集成核心范围 | 必要修改 / 适配 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P1 | 基础工程骨架、配置、Docker Compose、pytest 范式 | `SOURCE_REUSE` | `fastapi/full-stack-fastapi-template` | `f8c6c147` (2026-11-26) | MIT | `backend/app/core/config.py`、`security.py`、测试夹具与容器化规范 | 剔除 SQLModel 与前端模板；改用 SQLAlchemy 2.x + Alembic + 统一错误信封 |
| P1 | 用户认证、密码锁定、IP 限流、API Token | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` (2026-11-18) | MIT | `testjam/auth/{security,dependencies,lockout,ip_throttle}.py`、`models/{user,token}.py` | 增加 `Organization` 一级多租户归属与中文错误文案；接入 Redis 限流 |
| P1 | 项目、成员、环境、权限判定、出站 SSRF 防护 | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` (2026-11-18) | MIT | `testjam/models/{project,environment}.py`、`services/{permissions,outbound_http,integration_crypto}.py` | 移除非必需的 `project_groups`/`custom_fields`；增加 `organization_id` 隔离与项目授权目标白名单校验 |
| P1 | 组织（Organization）多租户隔离与全局统一响应/审计 | `CUSTOM_REQUIRED` | — | — | — | 组织 CRUD、组织成员角色、统一 `/api/v1` 错误信封与分页协议 | 最小化自研，作为 `core/` 与 `modules/system/` 公共基座 |
| P2 | 测试需求、范围树、策略、测试点、套件树、测试用例、版本回滚、多格式导入导出（CSV/Excel/XMind）、用例生成审核闭环与可编排业务场景 | `SOURCE_REUSE` + `CUSTOM_REQUIRED` | `jamofer/testjam`（核心资产/导入/修订/JUnit）+ 领域自研 | `c23f6767` (2026-11-18) | MIT | 真实复用 `testjam/services/case_csv_import.py`（`_SuiteResolver`、分隔符嗅探、编码回退、列别名、行校验与重复检测）、`models/{testcase,case_revision,testplan}.py`、`defusedxml` JUnit 导入 | 拆分为 `services/` 与 `routers/` 领域子包；扩展 Excel/XMind 预览+字段映射+部分成功策略、需求→测试点→用例覆盖率、Agent 生成审核闭环、业务场景编排与统一软删除回收站（详见 `docs/v2/test-management-oss-migration-evidence.md`） |
| P2 | 测试计划、测试执行、测试结果、CI JUnit 导入 | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` (2026-11-18) | MIT | `testjam/models/{testplan,execution}.py`、`routers/{testplans,executions/*}.py` | 将结果结构统一接入 V2 公共 `TestRun` / `TestResult` / `Artifact` 协议 |
| P2 | 缺陷管理、活动流、关联用例与执行 | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` (2026-11-18) | MIT | `testjam/models/bug.py`、`routers/bugs.py`、`services/{bug_numbering,bug_activity,bug_reports}.py` | 拆分为 `state_machine/defect_service/activity_service/io_service/analytics_service/share_service`；补齐服务端状态机、附件截图、批量修改/导入导出、趋势分析与飞书受控匿名分享；参考 Plane/OpenProject/Tesbo 产品设计（不复制源码） |
| P2 | 报告、公开只读报告、Allure 报告中心、安全 JUnit 导入与通知 | `SOURCE_REUSE` + `SERVICE_INTEGRATION` | `jamofer/testjam` + `allure-framework/allure2` + `defusedxml` | `c23f6767` / Allure 2 | MIT / Apache-2.0 / PSF-2.0 | `testjam/models/{public_report,notification,webhook}.py`、`result_imports.py`；Allure 真实 Results 与静态包协议 | 严禁伪造 Allure HTML 与空运行假通过；支持 6 类统一报告、Allure 历史版本/在线预览/清理、幂等安全 JUnit XML 导入、站内通知与脱敏飞书机器人渠道 |
| P2 | 统一回收站与软删除注册契约 | `CUSTOM_REQUIRED` | — | — | — | `recycle_bin/registry.py`（`SoftDeleteHandler` 契约）、`recycle_service.py`、永久删除审批与保留期清理 | 各业务模块自行注册恢复/冲突/依赖校验，回收站不直接跨模块操作 ORM |
| P2 | 接口集合、接口定义与 OpenAPI 导入 | `CUSTOM_REQUIRED` | 参考 `usebruno/bruno` Schema 设计 | `80313f8f` (仅结构参考) | MIT | 接口集合、接口定义、环境/变量引用、OpenAPI 3.x 导入解析 | 不引入 Node.js 运行时；用 Python 原生 Pydantic 模型 + `PyYAML` 最小化实现并与执行引擎共用数据结构 |
| P3 | API 自动化与 OpenAPI 契约测试（唯一接口执行体系） | `SDK_INTEGRATION` | `schemathesis/schemathesis` + `httpx` | `4.34.4` (`eacbee42`) | MIT | OpenAPI 契约解析、Schema 校验、用例生成与执行 | 底层传输统一注入 `outbound_http.GuardedTransport` 防 SSRF，结果直写统一 `TestResult`；**不引入** HttpRunner / bruno-cli 形成多套体系 |
| P3 | 测试数据工厂（独立工具函数） | `SOURCE_REUSE` | `GeniusQA/GeniusQA` | `4e036857` (2026-11-11) | MIT | `Ntesterc_data_factory/tools/{crontab,encoding,encryption,json,random,string,test_data}_tools.py` | 替换 `xml.etree.ElementTree` 为 `defusedxml` 防 XXE；剔除任何本地文件读写方法防路径穿越 |
| P3 | 测试数据工厂（动态假数据生成） | `SDK_INTEGRATION` | `joke2k/faker` | `40.63.0` | MIT | 白名单方式暴露中英文常用 Faker 生成器 | 禁止 `eval`/`exec` 执行用户代码 |
| P3 | Web UI 自动化 | `SDK_INTEGRATION` | `microsoft/playwright-python` | `1.64.0+` | Apache-2.0 | 受控结构化步骤执行、截图/Trace 产物归档 | 仅允许白名单动作集、隔离 BrowserContext、校验项目授权域名 |
| P3 | HTTP Mock 服务 | `SERVICE_INTEGRATION` | `wiremock/wiremock` | Docker 官方镜像 | Apache-2.0 | 通过 WireMock Admin API 管理项目级 Stub 映射与请求日志 | 平台仅保存元数据与路由前缀隔离，不自研 HTTP Mock 代理服务器 |
| P3 | 授权范围内安全测试 | `SERVICE_INTEGRATION` | `zaproxy/zaproxy` | Docker 官方镜像 | Apache-2.0 | 通过 ZAP API 调度被动/授权主动扫描，导入告警为统一 `TestResult`/`Defect` | 强制校验项目授权目标与非生产环境标识，严禁未授权主动扫描 |
| P3 | 自动化流水线与 Allure 报告 | `SERVICE_INTEGRATION` | Dagu / Jenkins / 云效 / Allure | 外部服务 / CLI | Apache-2.0 / 外部 | 统一作业调度与 CI 触发、Allure 静态报告生成与元数据托管 | 通过 `integrations/` 统一回调与产物归档，不维护多套调度器 |
| P4 | Agent Runtime（唯一 Agent 框架，禁用 LangGraph） | `SDK_INTEGRATION` | `pydantic/pydantic-ai` (`pydantic-ai-slim[openai,anthropic]`) | `2.77.0` (`8085ad74`) | MIT | `FunctionToolset`、`Tool.from_schema`、`ModelMessagesTypeAdapter`、`DeferredToolRequests`/`DeferredToolResults`、`Agent.iter()` 真流式、`RunUsage`、`OpenAIChatModel`/`AnthropicModel` | 彻底删除 `langgraph`；持久化原生消息历史/摘要/审批与工具审计日志于统一 PostgreSQL 表；工作台交互参考 ARTEX（禁止复制 ARTEX 代码） |
| P4 | 可观测性与追踪 | `SDK_INTEGRATION` | `open-telemetry/opentelemetry-python` + `langfuse/langfuse` | `opentelemetry-api 1.45.2` / `langfuse 5.2.0` | Apache-2.0 / MIT | OpenTelemetry Span 埋点 + Langfuse Trace 事件关联 | 未配置 Langfuse Key 时自动 no-op；API Key 加密落库，绝不进入日志与 Prompt |
| P4 | MCP 协议接入与工具治理 | `SDK_INTEGRATION` | `modelcontextprotocol/python-sdk` | `mcp 2.3.0` | MIT | `ClientSession`、`stdio_client`、`streamable_http_client`、工具发现与 `inputSchema` 参数校验 | 默认禁止 stdio 任意命令执行权限；所有 MCP 返回值视为不可信数据（`UNTRUSTED_MCP_DATA`）；调用统一写入 `tool_execution_logs` |
| P4 | 知识库管理与混合检索（RAG） | `SDK_INTEGRATION` + `SERVICE_INTEGRATION` + `CUSTOM_REQUIRED` | `pgvector/pgvector` + `pgvector/pgvector-python` + `jieba` + `pypdf` + `python-docx` + `openpyxl` + `PyYAML`（可选外部 `docling-serve` / OpenAI-Compatible Embedding & Rerank API / 本地 `FlagEmbedding`） | `pgvector 0.8.7` / `pgvector-python 0.5.1` / `jieba 0.42.1` / `pypdf 6.21.4` / `python-docx 1.2.0` | PostgreSQL / MIT / BSD-3-Clause | PostgreSQL 原生 `Vector` + 多维度 partial HNSW 索引、GIN `TSVECTOR` + `pg_trgm` 中文关键词检索、RRF 融合、统一 `ModelConfig` Embedding/Rerank 适配、多格式解析、版本管理与业务资产授权同步 | 不迁移 RAGFlow/Haystack 整套框架；不强制在主服务安装 PyTorch/Docling 重型依赖；检索片段统一标记 `UNTRUSTED_KNOWLEDGE` 防 Prompt Injection |
| P5 | LLM / RAG / ASR / 说话人 / AI 安全评测 | `SDK_INTEGRATION` + `SERVICE_INTEGRATION` | `DeepEval`、`JiWER`、`pyannote.metrics`、`Promptfoo` | 稳定版 | Apache-2.0 / MIT | 统一通过 `ai_evaluation` 模块调用专业评测库/CLI，写入统一 `TestResult` 与扩展指标 JSONB | 不再为单一评测域建 36 张表（旧 `asr_evaluation` 36 张表收敛为统一评测协议） |
| P1–P6 | 前端统一组件与中后台页面 | `SDK_INTEGRATION` | `antd` 5 + `@ant-design/pro-components` + React Query + React Router + Axios | 稳定版 | MIT | `ProLayout`、`ProTable`、`ModalForm`/`DrawerForm`、`ProDescriptions` | 仅引入 ProComponents，**不引入 Umi 工程**；全部采用 TypeScript strict |

---

## 2. `SOURCE_REUSE` 详细台账（必填 10 项规范）

### 2.1 TestJam 后端核心业务复用

- **功能名称**：认证与权限、项目管理、测试管理（套件/用例/计划/执行/结果/JUnit 导入）、缺陷管理、公开报告、通知与 Webhook、SSRF 防护与凭据加密
- **来源仓库**：`https://github.com/jamofer/testjam`
- **固定 Commit**：`c23f6767d9577e2fad0050bfef88cd54b1cd69cc`（v1.1.2，2026-11-18）
- **来源文件路径**：
  - `backend/testjam/auth/{security,dependencies,lockout,ip_throttle}.py`
  - `backend/testjam/models/{user,token,project,environment,testcase,case_revision,testplan,execution,bug,public_report,notification,webhook}.py`
  - `backend/testjam/services/{permissions,outbound_http,integration_crypto,case_csv_import,bug_numbering,bug_activity,public_reports,execution_reports,webhook_dispatch}.py`
  - `backend/testjam/routers/{auth,projects,members,environments,suites,cases,testplans,executions/*,bugs,public_reports,notifications,webhooks}.py`
- **许可证**：MIT License（`Copyright (c) 2019 Javier Moragón`）
- **直接复用的代码**：密码与 JWT 工具、登录失败锁定、DNS Pinning SSRF 防护传输层（`GuardedTransport`）、Fernet 凭据加密、JUnit XML（`defusedxml`）解析器、缺陷编号与活动记录、公开报告令牌访问、Webhook 异步投递核心逻辑。
- **必要修改的代码**：
  1. 按 V2 模块化单体目录重组至 `backend/app/core/` 与 `backend/app/modules/{system,projects,test_management,defects,reports}/`；
  2. 为 `Project` 及下游查询补齐 `organization_id` 一级租户隔离；
  3. 统一 API 响应错误信封 `{code, message, request_id}` 与分页协议，业务提示文案统一中文；
  4. 裁减与 V2 无关的表（如 `project_groups`、`custom_fields`、`version_attachments`、`mentions`），控制第一阶段总表数在 40–60 预算内；
  5. 放弃 TestJam 的 JS/JSX 前端，前端使用 React 18 + TypeScript strict + Ant Design 5 + ProComponents 重建。
- **依赖关系**：`fastapi`、`sqlalchemy>=2.0`、`alembic`、`psycopg[binary]`、`pydantic>=2.10`、`PyJWT`、`bcrypt`、`cryptography`、`httpx`、`defusedxml`、`openpyxl`、`redis`、`slowapi`。
- **对应测试**：P0 已在隔离环境实测运行 TestJam 原生核心 pytest 套件；P1/P2 迁移后在 `backend/tests/` 重建对应的组织隔离、权限、CRUD、导入、SSRF 拦截自动化测试。
- **后续维护方式**：以固定 commit 单向 vendor 裁剪吸收，后续上游关键安全修复（如 `outbound_http.py`）按需 cherry-pick 同步并更新本矩阵 commit 记录。

### 2.2 GeniusQA 数据工厂工具函数复用

- **功能名称**：测试数据工厂离线/无状态工具集（Crontab 解析、编解码、摘要与密钥生成、JSON/YAML 处理、随机数据、字符串处理、测试业务数据生成）
- **来源仓库**：`https://github.com/GeniusQA/GeniusQA`
- **固定 Commit**：`4e036857b5d37cd6c7503627ee7acb3ac6655136`（2026-11-11）
- **来源文件路径**：`backend/app/api/v1/Ntesterc_module/Ntesterc_data_factory/tools/{crontab_tools,encoding_tools,encryption_tools,json_tools,random_tools,string_tools,test_data_tools}.py`
- **许可证**：MIT License（`Copyright (c) 2026 rebortacconut`）
- **直接复用的代码**：7 个纯 Python 工具类（无 `eval`/`exec`/`subprocess`）。
- **必要修改的代码**：
  1. 替换 `json_tools.py` 中的标准库 `xml.etree.ElementTree` 为 `defusedxml`，消除 XXE 风险；
  2. 审查并移除 `encoding_tools.py` 中涉及本地文件路径读写的接口，杜绝路径穿越；
  3. 统一方法返回结构为 Pydantic Schema，与 `Faker` 共同挂接至 `backend/app/modules/data_factory/`。
- **依赖关系**：Python 标准库 + `PyYAML` + `defusedxml` + `Faker`。
- **对应测试**：P0 已运行 `poc_geniusqa_data_factory.py` 验证导入与执行；P3 补充全工具函数单元测试与 XXE/非法输入负向测试。
- **后续维护方式**：作为纯工具函数库吸收进 `modules/data_factory/tools/`，由平台自身单元测试保障维护。

### 2.3 FastAPI Full Stack Template 基础工程规范复用

- **功能名称**：FastAPI 工程结构、配置管理、Docker Compose 启动与健康检查、pytest 测试夹具组织
- **来源仓库**：`https://github.com/fastapi/full-stack-fastapi-template`
- **固定 Commit**：`f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd`（2026-11-26）
- **来源文件路径**：`backend/app/core/config.py`、`backend/scripts/prestart.sh`、`compose.yml`、`backend/tests/conftest.py`
- **许可证**：MIT License（`Copyright (c) 2019 Sebastián Ramírez`）
- **直接复用的代码**：`pydantic-settings` 环境变量校验与生产密钥防默认占位符校验、`prestart` 迁移检查与容器编排结构。
- **必要修改的代码**：完全不引入 `SQLModel`（改用纯 SQLAlchemy 2.x Declarative）；不引入其前端 Chakra/TanStack Router 工程。
- **依赖关系**：`pydantic-settings`、`fastapi`、`uvicorn`、`alembic`。
- **对应测试**：P1 启动健康检查、配置安全校验测试及 Docker Compose 启动验证。
- **后续维护方式**：作为 P1 初始化模板吸收，后续按平台自身演进维护。
