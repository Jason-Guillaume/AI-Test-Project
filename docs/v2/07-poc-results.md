# 07 - P0-P1 最小 PoC 实测记录与最终选型结论

> 所有 PoC 均在隔离环境或 V2 独立工程中真实运行；未提供外部 LLM API Key 时使用明确标记的确定性测试替身验证接口契约，绝不声称已完成真实外部模型验证。

## 1. PoC 实测总览

| PoC 项目 | 验证内容 | 执行命令 / 环境 | 实测结果 | 备注 |
| --- | --- | --- | --- | --- |
| 1. FastAPI 基础工程启动与 PostgreSQL 持久化 | 空库 `testplatform_v2` `alembic upgrade head`、`seed_admin`、`/healthz` `/readyz`、11 张表持久化与 RBAC/越权测试 | `alembic upgrade head` + `pytest tests/ -v`（Python 3.14.5 + PostgreSQL 16） | **通过（6/6 passed）** | 容器与宿主机双验证通过 |
| 2. TestJam 测试管理闭环 | 认证、项目、用例、执行、结果、缺陷、公开报告、SSRF 防护、Webhook 8 个核心测试文件 | `UPLOAD_DIR=<tmp> pytest tests/test_{auth,projects,cases,executions,bugs,public_reports,outbound_http,webhooks}.py -q` | **通过（199 passed, 0 failed，13.10s）** | 验证可作为 P1/P2 核心源码提供方 |
| 3. Bruno 接口集合导入与执行 | 审查 `bruno-converters` 源码 + 构造 `bruno.json`/`health.bru` 并执行 `npx --yes @usebruno/cli run` | Node 22 + 本地临时 HTTP 服务 | **CLI 拉取遇 `ECONNRESET` 网络中断；源码结构已核验** | 进一步证实后端不应依赖 Node 子进程执行器，选用原生 Python `Schemathesis + httpx` |
| 4. Schemathesis OpenAPI 解析与执行 | FastAPI OpenAPI 3.1 自动发现操作、构造请求并做契约响应校验 | `poc_api_runner.py`（`schemathesis 4.34.4`） | **通过（2/2 operations validated）** | 确定为唯一接口自动化执行核心 |
| 5. ProComponents + React 18 + Vite + Antd 5 兼容 | 安装 `@ant-design/pro-components` 与 `openapi-typescript`，构建含 `ProLayout`/`ProTable`/`ModalForm`/`ProDescriptions` 的 6 个真实页面 | `npm run gen:api && npm run typecheck && npm run build`（Vite 8.3.8） | **通过（0 TS 错误，built in 891ms）** | 需加 `--legacy-peer-deps` 适配 React 18 |
| 6. Pydantic AI（无 LangGraph）工具调用、结构化输出与 SSE 流式响应 | 确认 `langgraph` 未安装；用 `FunctionModel` 测试替身验证 `deps_type` 权限注入、SSRF 拦截、`CaseDraft` 结构化输出及 FastAPI `text/event-stream` SSE 推送 | `poc_pydantic_ai.py` + `poc_pydantic_ai_sse.py`（`pydantic-ai-slim 2.77.0`） | **通过（测试替身契约验证通过；真实外部 LLM 未验证）** | 确定为唯一 Agent Runtime |
| 7. GeniusQA 数据工厂工具 + Faker | 安全扫描（0 `eval/exec`）+ 真实导入执行 `EncodingTools` + `Faker("zh_CN")` | `poc_geniusqa_data_factory.py`（`Faker 40.63.0`） | **通过** | P3 复用时替换 XML 解析为 `defusedxml` |

## 2. 最终选型与淘汰原因汇总

- **最终采用**：FastAPI + SQLAlchemy 2.x + Alembic + PostgreSQL + Redis（后端）；React 18 + TS strict + Vite + Ant Design 5 + ProComponents + React Query + Axios + `openapi-typescript`（前端）；`TestJam`（后端测试/缺陷/SSRF 源码复用）；`Schemathesis + httpx`（唯一接口执行）；`GeniusQA tools + Faker`（数据工厂）；`Pydantic AI`（唯一 Agent Runtime）。
- **淘汰清单与原因**：
  - `LangGraph`：总控强制禁止，复杂度高且造成多套状态机并存；
  - `ThoroTest` / `TestHub` / `MeterSphere` / `ARTEX`：分别为 Commons Clause / GPL-3.0 / 双许可 Java / AGPL-3.0 Go，存在许可证或技术栈阻塞，禁止源码复制；
  - `HttpRunner`：已全面转向 Go 实现，无 Python 包；
  - `Bruno CLI`：Node.js 生态跨语言运维成本高且难以统一复用后端 `GuardedTransport` SSRF 防护，仅参考其 Schema 设计；
  - `SQLModel` / `Umi`：与强制技术栈（SQLAlchemy 2.x / Vite + React Router）冲突。
