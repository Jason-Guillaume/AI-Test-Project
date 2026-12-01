# AI-Test-Project V2 源码迁移与开源集成台账（Source Migration Matrix）

> 本台账基于 `rebuild/v2` 最新全量工程治理后的真实源码状态生成，严格区分以下 6 类实现方式：
> - **`SOURCE_REUSE`**：合法复用 MIT / Apache-2.0 等宽松许可开源项目的实际源码或算法结构（经固定 Commit 与许可证核验）。
> - **`SDK_INTEGRATION`**：通过 Python / npm 包管理直接集成成熟开源 SDK 或库，且真实业务主链路存在有效调用与自动化回归测试。
> - **`CLI_INTEGRATION`**：通过受控子进程/容器调用独立开源 CLI 工具（非源码链接），工具未安装时明确返回不可用状态。
> - **`SERVICE_INTEGRATION`**：通过 HTTP / Admin API 集成独立本地专业服务（按需启用 Docker Compose Profile）。
> - **`DESIGN_REFERENCE`**：仅参考产品或架构设计，严禁复制源码。
> - **`CUSTOM_REQUIRED`**：平台自身多租户/权限/业务编排规则，无法由第三方直接替代。

---

## 1. 全平台开源能力与实现方式总表

| 业务领域 | 实现方式 | 组件 / 来源 | 许可证 | 实际调用位置与验收状态 |
| --- | --- | --- | --- | --- |
| 平台骨架与配置安全 | `SOURCE_REUSE` | `fastapi/full-stack-fastapi-template` (`f8c6c147`) | MIT | `backend/app/core/config.py`、`security.py`、`backend/tests/conftest.py`（已实测通过） |
| 认证、SSRF 防护、凭据加密与测试管理核心模式 | `SOURCE_REUSE` | `jamofer/testjam` (`c23f6767`) | MIT | `backend/app/core/{outbound_http,crypto}.py`、`modules/test_management/services/import_confirm_service.py`、`modules/defects/`、`modules/reports/junit_import_service.py`（已实测通过） |
| Agent 运行时（唯一框架） | `SDK_INTEGRATION` | `pydantic-ai-slim[openai,anthropic]` | MIT | `backend/app/modules/agents/{runtime,streaming,toolset_builder,run_persistence,approval_service}.py`（原生 `Agent.iter()` 真流式、`FunctionToolset`、`DeferredToolResults`、`ModelMessagesTypeAdapter`、`RunUsage`，已实测通过） |
| MCP 协议接入 | `SDK_INTEGRATION` | `mcp` (MCP Python SDK) | MIT | `backend/app/modules/agents/mcp_manager.py`（`ClientSession`、`stdio_client`、`streamable_http_client`，默认禁止任意命令执行，已实测通过） |
| 可观测性与链路追踪 | `SDK_INTEGRATION` | `opentelemetry-api` + `langfuse` | Apache-2.0 / MIT | `backend/app/modules/agents/runtime.py`（未配置 Key 自动 no-op） |
| 异步任务队列（唯一队列） | `SDK_INTEGRATION` | `rq` + `redis` | BSD-2-Clause / BSD-3-Clause | `backend/app/modules/execution/rq_dispatcher.py`、`backend/app/workers/rq_worker.py`（正式环境默认 `rq`，禁止静默降级） |
| 定时调度 | `SDK_INTEGRATION` | `apscheduler` + `croniter` | MIT | `backend/app/modules/automation/scheduler.py`、`backend/app/workers/scheduler_entry.py`（Redis 分布式锁防多实例重复触发） |
| HTTP 客户端与契约测试 | `SDK_INTEGRATION` | `httpx` + `schemathesis` + `hypothesis` + `jsonpath-ng` + `jsonschema` | BSD / MIT / MPL-2.0 | `backend/app/modules/api_testing/{http_executor,contract_runner}.py`（统一注入 `GuardedTransport` 防 SSRF，已实测通过） |
| 测试数据工厂 | `SDK_INTEGRATION` | `Faker` + `hypothesis` + `polyfactory` | MIT / MPL-2.0 | `backend/app/modules/data_factory/{generators,template_service,pool_service}.py`（已彻底移除旧文档中已不存在的 GeniusQA 工具文件引用） |
| Web UI 自动化 | `SDK_INTEGRATION` | `playwright` | Apache-2.0 | `backend/app/modules/web_testing/{browser_runtime,locator_resolver,action_handlers,evidence_collector,explorer}.py`（原生定位与自动等待，已实测通过） |
| RAG 向量与中文混合检索 | `SDK_INTEGRATION` | `pgvector` + `jieba` + `pypdf` + `python-docx` + `openpyxl` + `PyYAML` | PostgreSQL / MIT / BSD-3-Clause | `backend/app/modules/knowledge/{embedding,indexing,retrieval,retrieval_recall,retrieval_fusion,parsers_structured}.py`（正式环境禁止 `local_hash` 伪向量，已实测通过） |
| 安全 XML 解析 | `SDK_INTEGRATION` | `defusedxml` | PSF-2.0 | `backend/app/modules/reports/junit_import_service.py`、`modules/test_management/services/export_service.py`（已实测通过） |
| 受控本地 Git 操作 | `CLI_INTEGRATION` | Git CLI | GPL-2.0（独立 CLI 子进程） | `backend/app/modules/automation/local_project_service.py`（独立进程调用，无源码链接） |
| 测试报告生成 | `CLI_INTEGRATION` | Allure 2 CLI + `allure-pytest` | Apache-2.0 | `backend/app/modules/reports/allure_service.py`、`modules/automation/result_archiver.py`（未安装 Allure CLI 时明确返回不可用，严禁伪造 HTML） |
| HTTP Mock 引擎 | `SERVICE_INTEGRATION` | WireMock (`wiremock/wiremock:3.10.0-alpine`) | Apache-2.0 | `docker-compose.v2.yml` (`profiles: ["mock"]`) + `backend/app/modules/mocking/service.py` |
| 安全扫描引擎 | `SERVICE_INTEGRATION` | OWASP ZAP (`ghcr.io/zaproxy/zaproxy:stable`) | Apache-2.0 | `docker-compose.v2.yml` (`profiles: ["security"]`) + `backend/app/modules/security_testing/zap_client.py`（未启动 ZAP 时明确报错，不伪造成功） |
| 前端组件与契约生成 | `SDK_INTEGRATION` | `antd` 5 + `@ant-design/pro-components` + `@xyflow/react` + `@monaco-editor/react` + `@tanstack/react-query` + `echarts` + `openapi-typescript` | MIT | `frontend/src/domains/`、`frontend/src/api/schema.d.ts`（已实测编译与类型零错误） |
| 对话与业务分栏 | `SDK_INTEGRATION` | Ant Design X 1.5.0 / react-resizable-panels 2.1.9 | MIT | `AgentConversation.tsx`、`SplitWorkspace.tsx` |
| 本地工程质量门禁 | `SDK_INTEGRATION` | `ruff` + `import-linter` + `eslint` + `typescript` | MIT / BSD-2-Clause | `scripts/quality_gate.py`、`scripts/gate_checks.py`（纯本地执行，零外部 CI） |
| 多租户权限、软删除回收站、本地 Runner 隔离 | `CUSTOM_REQUIRED` | 平台核心域逻辑 | — | `backend/app/modules/{system,projects,recycle_bin}/`、`backend/app/modules/automation/isolation.py`（与平台组织/项目 RBAC 及审计深度耦合，无通用现成替代） |
| 仅作产品设计参考（禁复制源码） | `DESIGN_REFERENCE` | ARTEX / MeterSphere / Plane / OpenProject / Thorotest / TestHub / Bruno / HttpRunner | AGPL / GPL / Commons Clause / 栈冲突 | 严禁复制任何源码进入本仓库 |

---

## 2. 已清理的历史不实声明说明

- 已删除旧版台账中关于 `GeniusQA`（`backend/app/modules/data_factory/tools/*.py`）的过时源码复用声明，当前数据工厂已完全收敛至 `Faker` + `Hypothesis` + `Polyfactory` 原生 SDK 集成。
- 已删除旧版文档中残留的 AI/ASR/说话人评测（`DeepEval`、`pyannote.metrics`、`Promptfoo`、`jiwer`、`funasr`）与外部 CI 平台（Jenkins/Dagu/云效）相关描述。
