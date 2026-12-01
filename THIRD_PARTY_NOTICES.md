# Third-Party Notices and Licenses

本项目（AI-Test-Project V2）在合规审查许可证的前提下，复用或集成了以下开源项目的源码、SDK 或独立服务。本文档记录所有已审查第三方项目的许可证类型、版权声明及采用方式。

> **合规红线**：任何 AGPL、GPL、Commons Clause（非商业限制条款）或无明确许可证的项目，均**禁止复制源码**，仅可作为产品需求或交互设计参考。

---

## 1. 源码复用项目（`SOURCE_REUSE`）

### 1.1 TestJam (`jamofer/testjam`)
- **仓库地址**：https://github.com/jamofer/testjam
- **审查固定提交**：`c23f6767d9577e2fad0050bfef88cd54b1cd69cc`
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2019 Javier Moragón`
- **复用范围**：后端测试管理、缺陷管理、执行与结果导入、公开报告、出站 HTTP SSRF 防护与凭据加密模式。

### 1.2 GeniusQA (`GeniusQA/GeniusQA`)
- **仓库地址**：https://github.com/GeniusQA/GeniusQA
- **审查固定提交**：`4e036857b5d37cd6c7503627ee7acb3ac6655136`
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2026 rebortacconut`
- **复用范围**：`backend/app/modules/data_factory/tools/` 下的 7 个独立无副作用数据工厂工具模块（复用时已将 XML 解析替换为 `defusedxml` 防 XXE 并剔除本地文件读写方法）。

### 1.3 FastAPI Full Stack Template (`fastapi/full-stack-fastapi-template`)
- **仓库地址**：https://github.com/fastapi/full-stack-fastapi-template
- **审查固定提交**：`f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd`
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2019 Sebastián Ramírez`
- **复用范围**：工程目录组织、配置与安全启动规范、Docker Compose 部署模式及 pytest 夹具范式（未引入 SQLModel 与其前端模板）。

---

## 2. 已集成 SDK 与依赖库（`SDK_INTEGRATION`）

| 项目 / 库 | 仓库 | 状态 | 许可证 | 用途 |
| --- | --- | --- | --- | --- |
| Pydantic AI (`pydantic-ai-slim`) | https://github.com/pydantic/pydantic-ai | **已集成** | MIT | V2 唯一 Agent Runtime SDK（替代 LangGraph） |
| Schemathesis | https://github.com/schemathesis/schemathesis | **已集成** | MIT | OpenAPI 契约解析、校验与接口自动化执行 |
| Faker | https://github.com/joke2k/faker | **已集成** | MIT | 测试数据工厂动态假数据生成 |
| defusedxml | https://github.com/tiran/defusedxml | **已集成** | PSF-2.0 | 防 XXE 安全 XML 解析 |
| Playwright Python | https://github.com/microsoft/playwright-python | **已集成** | Apache-2.0 | Web UI 自动化执行与前端 E2E 回归 |
| MCP Python SDK | https://github.com/modelcontextprotocol/python-sdk | **已集成** | MIT | MCP 协议客户端接入 |
| pgvector & pgvector-python | https://github.com/pgvector/pgvector / https://github.com/pgvector/pgvector-python | **已集成** | PostgreSQL License / MIT | PostgreSQL 原生语义向量存储与多维度局部 HNSW 近似最近邻检索 |
| jieba | https://github.com/fxsjy/jieba | **已集成** | MIT | 中文搜索引擎模式分词，驱动 PostgreSQL GIN `TSVECTOR` 关键词召回 |
| pypdf | https://github.com/py-pdf/pypdf | **已集成** | BSD-3-Clause | PDF 文档按页提取正文与页码引用 |
| python-docx | https://github.com/python-openxml/python-docx | **已集成** | MIT | Word `.docx` 标题层级与表格结构解析 |
| Langfuse | https://github.com/langfuse/langfuse | **已集成** | MIT（核心） | LLM 调用可观测与 Trace 采集（配置驱动） |
| Ruff | https://github.com/astral-sh/ruff | **已集成** | MIT | Python 代码格式化、静态 Lint 与圈复杂度门禁 |
| Import Linter | https://github.com/seddonym/import-linter | **已集成** | BSD-2-Clause | Python 模块化单体依赖边界与循环依赖门禁 |
| Ant Design 5 & ProComponents | https://github.com/ant-design/pro-components | **已集成** | MIT | 前端统一布局/表格/表单标准组件 |
| openapi-typescript | https://github.com/openapi-ts/openapi-typescript | **已集成** | MIT | 从后端 OpenAPI 自动生成前端 TypeScript 类型 |
| TanStack React Query | https://github.com/TanStack/query | **已集成** | MIT | 前端服务端状态与请求缓存管理 |
| RQ (Redis Queue) | https://github.com/rq/rq | **已集成** | BSD-2-Clause | 原生任务调度异步队列分发 SDK（经与 DBOS Transact PoC 对比后唯一选型） |
| APScheduler | https://github.com/agronholm/apscheduler | **已集成** | MIT | 本地流水线按需 Cron 定时调度 |

> 说明：P0 阶段曾评估的 `LiteLLM`、`DeepEval` 与 `pyannote.metrics` 在 P4-P5 实际落地时为保持依赖精简与 Python 3.14 兼容性未强制引入（模型适配已由 Pydantic AI OpenAI-Compatible 协议层覆盖，说话人 DER 采用确定性 10ms 网格 RTTM 计算）。

---

## 3. 外部服务与独立执行器适配（`SERVICE_INTEGRATION`）

| 组件 | 仓库 | 许可证 | 集成状态 |
| --- | --- | --- | --- |
| WireMock | https://github.com/wiremock/wiremock | Apache-2.0 | 适配器就绪（内置轻量 Mock 已实测） |
| OWASP ZAP | https://github.com/zaproxy/zaproxy | Apache-2.0 | 适配器就绪（需独立部署 ZAP 实例联调） |
| Allure Framework (`allure2`) | https://github.com/allure-framework/allure2 | Apache-2.0 | 已对接真实 Allure Results 与静态报告归档托管（严禁伪造 HTML） |
| Docling Serve | https://github.com/docling-project/docling | MIT | 可选外部 HTTP 适配就绪（通过 `DOCLING_SERVE_URL` 接入复杂版面 PDF，避免主服务安装 PyTorch） |
| FlagEmbedding (BGE) | https://github.com/FlagOpen/FlagEmbedding | MIT | 优先通过 OpenAI/Rerank API 接入（Xinference/vLLM/TEI/SiliconFlow），可选本地按需动态加载 |
| Promptfoo | https://github.com/promptfoo/promptfoo | MIT | 预留扩展（V2 已内置 AI 安全探针集评测） |
| Allure 2 CLI | https://github.com/allure-framework/allure2 | Apache-2.0 | **已实测集成**（真实静态报告生成，禁止伪造 HTML） |
| Git CLI | https://git-scm.com | GPL-2.0（独立 CLI 子进程调用，非源码链接） | **已实测集成**（受控本地工作区状态与分支切换） |

---

## 4. 仅作产品/设计参考的项目（禁止源码复制）

以下项目因许可证限制（AGPL / GPL / Commons Clause）或主技术栈冲突，**严禁复制其任何源码进入本仓库**：

| 项目 | 仓库 | 审查提交 | 许可证 | 禁止源码复用原因 |
| --- | --- | --- | --- | --- |
| ARTEX | https://github.com/RuoJi6/ARTEX | `6bbeac588d04e4640ca1655b81666e3c411ac0d6` | **GNU AGPL-3.0** | 强传染性 AGPL 许可 + Go/Next.js 栈 |
| Thorotest | https://github.com/ecamuto/thorotest | `f388bded8094dae2b93116382f93200b19db01cf` | **Commons Clause v1.0** | 非商业限制条款 |
| TestHub Platform | https://github.com/chenjigang4167/testhub_platform | `d75025e0cc84a1b4b3a172e57b3627ee7acb3ac6` | **GNU GPL-3.0** | 强传染性 GPL 许可 |
| MeterSphere | https://github.com/metersphere/metersphere | GitHub 主线 | **GPLv3 / 商业双许可** | 限制性许可 + Java 栈（仅作缺陷/测试管理产品设计参考） |
| Plane | https://github.com/makeplane/plane | GitHub 主线 | **GNU AGPL-3.0** | 强传染性 AGPL 许可（仅作缺陷视图与工作流设计参考） |
| OpenProject | https://github.com/opf/openproject | GitHub 主线 | **GNU GPL-3.0** | 强传染性 GPL 许可（仅作缺陷状态机与审批流设计参考） |
| Tesbo Test Manager | https://github.com/QAbleHQ/Tesbo-Test-Manager | GitHub 主线 | **Apache-2.0** | Next.js / NestJS 技术栈冲突（仅作测试管理与缺陷交互参考） |
| HttpRunner | https://github.com/httprunner/httprunner | `47996ed22fb19dd911e382002cceb898a2897f06` | Apache-2.0 | 已转向 Go 实现，不选作主接口执行器 |
| Bruno | https://github.com/usebruno/bruno | `80313f8fea83cbe1dfdfde4a150ec2a4d3760c02` | MIT | 仅参考 Schema 设计，不引入第二套执行器 |
