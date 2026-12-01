# Third-Party Notices and Licenses

本项目（AI-Test-Project V2）在合规审查许可证的前提下，复用或集成了以下开源项目的源码、SDK 或独立服务。本文档记录所有已审查第三方项目的许可证类型、版权声明及采用方式。

> **合规红线**：任何 AGPL、GPL、Commons Clause（非商业限制条款）或无明确许可证的项目，均**禁止复制源码**，仅可作为产品需求或交互设计参考。

---

## 1. 源码复用项目（`SOURCE_REUSE`）

### 1.1 TestJam (`jamofer/testjam`)
- **仓库地址**：https://github.com/jamofer/testjam
- **审查固定提交**：`c23f6767d9577e2fad0050bfef88cd54b1cd69cc`（2026-11-18）
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2019 Javier Moragón`
- **复用范围**：后端核心测试管理、缺陷管理、执行与 JUnit/CI 结果导入、公开报告、Webhook 投递、出站 HTTP SSRF 防护（`GuardedTransport`）及集成凭据加密模式。

### 1.2 GeniusQA (`GeniusQA/GeniusQA`)
- **仓库地址**：https://github.com/GeniusQA/GeniusQA
- **审查固定提交**：`4e036857b5d37cd6c7503627ee7acb3ac6655136`（2026-11-11）
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2026 rebortacconut`
- **复用范围**：`backend/app/api/v1/Ntesterc_module/Ntesterc_data_factory/tools/` 下的独立无副作用数据工厂工具函数（Crontab、编码、加密哈希、JSON/YAML、随机数据、字符串、测试数据生成；复用时替换 XML 解析为 `defusedxml` 并剔除本地文件读写方法）。

### 1.3 FastAPI Full Stack Template (`fastapi/full-stack-fastapi-template`)
- **仓库地址**：https://github.com/fastapi/full-stack-fastapi-template
- **审查固定提交**：`f8c6c147b12bb1c4d3253cc1b06f8b5ef81b10dd`（2026-11-26）
- **许可证**：MIT License
- **版权声明**：`Copyright (c) 2019 Sebastián Ramírez`
- **复用范围**：工程目录组织、配置与安全启动规范、Docker Compose 部署模式及 pytest 夹具范式（不引入 SQLModel 与其前端模板）。

---

## 2. SDK 与依赖库集成（`SDK_INTEGRATION`）

| 项目 / 库 | 仓库 | 审查提交 / 状态 | 许可证 | 用途 |
| --- | --- | --- | --- | --- |
| Pydantic AI | https://github.com/pydantic/pydantic-ai | `8085ad743d6b0b1cbb97c445abe2a745119f2524` | MIT | V2 唯一 Agent Runtime SDK（替代 LangGraph） |
| Schemathesis | https://github.com/schemathesis/schemathesis | `eacbee4252ed80157aaefe2237d721b1c9216b36` | MIT | OpenAPI 契约解析、校验与接口自动化执行引擎 |
| Faker | https://github.com/joke2k/faker | PyPI 稳定版 | MIT | 测试数据工厂动态假数据生成 |
| Ant Design ProComponents | https://github.com/ant-design/pro-components | npm 稳定版 | MIT | 前端统一表格/表单/布局标准组件 |
| Ant Design Pro | https://github.com/ant-design/ant-design-pro | 仅设计/组件模式参考 | MIT | 前端中后台页面交互规范参考（不引入 Umi） |
| Playwright Python | https://github.com/microsoft/playwright-python | PyPI 稳定版 | Apache-2.0 | Web UI 自动化执行引擎 |
| MCP Python SDK | https://github.com/modelcontextprotocol/python-sdk | PyPI 稳定版 | MIT | MCP 协议客户端接入 |
| LiteLLM | https://github.com/BerriAI/litellm | 仅使用 MIT 核心 SDK | MIT（核心） | 多模型统一调用适配（按需启用） |
| Langfuse | https://github.com/langfuse/langfuse | 仅使用 MIT 核心 SDK/OSS | MIT（核心） | LLM 调用可观测与 Trace 采集 |
| DeepEval | https://github.com/confident-ai/deepeval | P5 候选 | Apache-2.0 | LLM 与 RAG 质量评测 |
| JiWER | https://github.com/jitsi/jiwer | P5 候选 | Apache-2.0 | ASR CER/WER 评测指标 |
| pyannote.metrics | https://github.com/pyannote/pyannote-metrics | P5 候选 | MIT | 说话人分离（DER）评测指标 |

---

## 3. 外部服务与独立执行器集成（`SERVICE_INTEGRATION`）

| 组件 | 仓库 | 许可证 | 集成方式 |
| --- | --- | --- | --- |
| Playwright MCP | https://github.com/microsoft/playwright-mcp | Apache-2.0 | 独立 MCP 服务进程，供 Agent 受控浏览器操作 |
| WireMock | https://github.com/wiremock/wiremock | Apache-2.0 | 独立容器服务，HTTP Mock 管理与 Stub 托管 |
| OWASP ZAP | https://github.com/zaproxy/zaproxy | Apache-2.0 | 独立容器/守护进程，授权范围内 Web/API 安全测试 |
| Promptfoo | https://github.com/promptfoo/promptfoo | MIT | 独立 CLI 执行器，AI 安全与红队评测（P5） |
| Allure | https://github.com/allure-framework/allure2 | Apache-2.0 | 独立报告生成 CLI/服务（P3） |

---

## 4. 仅作产品/设计参考的项目（禁止源码复制）

以下项目因许可证限制（AGPL / GPL / Commons Clause）或主技术栈冲突，**严禁复制其任何源码进入本仓库**，仅保留合规记录以防误用：

| 项目 | 仓库 | 审查提交 | 许可证 | 禁止源码复用原因 |
| --- | --- | --- | --- | --- |
| ARTEX | https://github.com/RuoJi6/ARTEX | `6bbeac588d04e4640ca1655b81666e3c411ac0d6` | **GNU AGPL-3.0** | 强传染性 AGPL 许可 + Go/Next.js 栈；仅作 Agent 工作台交互设计参考 |
| Thorotest | https://github.com/ecamuto/thorotest | `f388bded8094dae2b93116382f93200b19db01cf` | **Commons Clause v1.0** | 非商业限制条款；仅作测试管理产品设计参考 |
| TestHub Platform | https://github.com/chenjigang4167/testhub_platform | `d75025e0cc84a1b4b3a172e57b386570b25eba25` | **GNU GPL-3.0** | 强传染性 GPL 许可；仅作业务设计参考 |
| MeterSphere | https://github.com/metersphere/metersphere | GitHub 主线 | **GPLv3 / 商业双许可** | 限制性许可 + Java 栈；仅作产品设计参考 |
| HttpRunner | https://github.com/httprunner/httprunner | `47996ed22fb19dd911e382002cceb898a2897f06` | Apache-2.0 | 已全面转向 Go 实现（无 Python 包），且近期活跃度下降，不选作主接口执行器 |
| Bruno | https://github.com/usebruno/bruno | `80313f8fea83cbe1dfdfde4a150ec2a4d3760c02` | MIT | Node.js/Electron 生态，仅参考其 Collection/Request Schema 与转换设计，不将其 CLI 作为第二套执行器 |
