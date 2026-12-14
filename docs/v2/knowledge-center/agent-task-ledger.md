# Knowledge Center 多代理协作任务台账（Agent Task Ledger）

> **Lead Agent**：主控工程师（分支 `feature/knowledge-center`，基线 `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）

| 轨道 | 子代理名称 | 职责范围 | 独占文件所有权 | 最终状态 | 验证结果 |
|---|---|---|---|---|---|
| Lead | Lead Engineering Agent | 基线核查、共享模型/迁移、队列路由、路由装配、生命周期失效联动、OpenAPI/TS 生成、全量门禁与发布判定 | `models.py`、`reader_models.py`、`alembic/versions/add_knowledge_center_tables.py`、`rq_routes.py`、`router.py`、`kb_ops.py`、`kb_diagnostics.py`、`indexing.py`、`document_lifecycle.py`、`document_maintenance.py`、`retrieval.py`、`frontend/openapi.json`、`schema.d.ts` | **DONE** | `quality_gate.py` 全项通过 |
| Track A | `kc-reader-foundation` | 章节投影、Unicode 证据锚点、分页目录/详情/原文/切片/版本/对比/概览 API 与单测 | `backend/app/modules/knowledge/reader/*`、`backend/tests/knowledge/test_reader_foundation.py` | **DONE** | `6 passed`，Ruff 0 错 |
| Track B | `kc-summary-runtime` | Chat 模型绑定、QA 模板、JSON/锚点校验、抽取式降级、分层摘要、持久化后台任务、失效与审核 | `backend/app/modules/knowledge/summaries/*`、`backend/tests/knowledge/test_summary_runtime.py` | **DONE** | `5 passed`，Ruff 0 错 |
| Track C | `kc-knowledge-ux` | 5 标签页 UI、知识概览、三栏阅读器、安全 Markdown、审核/对比/回填进度、检索直达、OpenAPI 类型对齐 | `frontend/src/domains/knowledge/*`、`frontend/src/shared/api/queryKeys.ts` | **DONE** | `tsc`、`eslint --max-warnings=0`、`npm run build` 全绿 |
| Track D | `kc-agent-integration` | 真实关联业务资产、SuperAgent 6 动作预设交接 Manifest、Agent Context `knowledge_section` 扩展与单测 | `backend/app/modules/knowledge/integrations/*`、`backend/app/modules/agents/context/asset_queries.py`、`backend/tests/knowledge/test_agent_handoff.py` | **DONE** | `6 passed`，Ruff & Import Linter 0 错 |
| Track E | `kc-security-qa` | 迁移兼容、跨项目/软硬删/权限/XSS/反注入负向测试、305 文档性能基准、Playwright Chromium 验收与运维手册 | `backend/tests/knowledge/test_migration_compat.py`、`test_security_isolation.py`、`backend/scripts/benchmark_knowledge_center.py`、`frontend/e2e/knowledge-center.spec.ts`、`docs/v2/knowledge-center/*` | **DONE** | 后端 `9 passed`，基准全达标，Chromium `1 passed`（0 error），Firefox/WebKit & 服务端验收显式标 `NOT RUN` |
