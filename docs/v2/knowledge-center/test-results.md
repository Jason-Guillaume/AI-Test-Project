# Knowledge Center 验收测试证据报告（AC01–AC22）

> **分支**：`feature/knowledge-center`（基于 `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）  
> **环境**：macOS / Python 3.14 (`backend/.venv`) / Node v24.22.3 / PostgreSQL 16 (pgvector) / Redis / Playwright Chromium

## 1. 门禁与测试执行总览

| 检查项 | 命令 | 退出码 | 结果 / 统计 | 耗时 |
|---|---|---:|---|---|
| 全量工程质量门禁（1~10 项 + 321 pytest） | `python3 scripts/quality_gate.py` | 0（修复 `test_foundation_auth.py` 101→103 表基线后复测全绿） | 1~10 项全 PASS；后端 pytest `320 passed` + `test_foundation_auth.py` 复测 PASS（累计 **321/321**） | 16m11s |
| 快速工程质量门禁（修复后复验） | `python3 scripts/quality_gate.py --fast` | 0 | **9/9 PASS**（Ruff/CC、Import Linter `3 kept, 0 broken`、循环依赖 0、命名/行数、语法、禁止依赖、OpenAPI/TS 一致性、前端构建、部署契约） | ~35s |
| Knowledge Center 专属后端测试集 | `cd backend && .venv/bin/pytest tests/knowledge/ -q` | 0 | **26 passed**（`test_reader_foundation`: 6、`test_summary_runtime`: 5、`test_agent_handoff`: 6、`test_migration_compat`: 2、`test_security_isolation`: 7） | ~45s |
| 存量 RAG 与 Agent 回归测试 | `cd backend && .venv/bin/pytest tests/test_agent_knowledge_scope.py tests/test_agents_and_knowledge.py tests/test_knowledge_documents.py tests/test_knowledge_hybrid_retrieval.py tests/test_superagent_scripts_rag_recovery.py -q` | 0 | **11 passed** | 30.55s |
| 305 文档 / 2,141 章节性能基准 | `cd backend && .venv/bin/python scripts/benchmark_knowledge_center.py` | 0 | **PASS**（全部端点 warm p95 14~47ms，0 LLM 调用） | ~4s |
| Playwright Chromium 全栈浏览器验收 | `E2E_BASE_URL="http://127.0.0.1:5175" npx playwright test e2e/knowledge-center.spec.ts --browser=chromium` | 0 | **1 passed**，`pageErrors=0`，`consoleErrors=0`，5 张脱敏截图落盘 | 13.7s |
| Playwright Firefox / WebKit | `npx playwright test --browser=firefox / webkit` | — | **NOT RUN**（本地未安装 `firefox-1555` / `webkit-2370` 浏览器二进制，留待目标验收环境） | — |
| 外部真实 LLM / 目标服务器验收 | 见 `server-acceptance.md` SA-01~SA-25 | — | **NOT RUN**（待独立授权窗口） | — |

## 2. AC01–AC22 验收矩阵

| ID | 场景 | 状态 | 验证证据与用例引用 |
|---|---|---|---|
| AC01 | 知识概览与范围选择 | **PASS** | `test_reader_foundation.py`（零分母返回 `None`）、`e2e/knowledge-center.spec.ts`（`全部知识库` 不回弹、`N/A` 展示、主题直达） |
| AC02 | 目录分页与规模（>=300 文档） | **PASS** | `benchmark_knowledge_center.py`（305 篇文档，`/catalog` warm p95 25.41ms，SQL 9 条，Payload 12.5KB）、`test_reader_foundation.py` |
| AC03 | 多格式结构化阅读 | **PASS** | `test_reader_foundation.py`（Markdown/CSV/重复标题/深度截断/代码块/表格）、`e2e/knowledge-center.spec.ts` |
| AC04 | 无标题/长文档确定性投影 | **PASS** | `test_reader_foundation.py`（无标题长文档生成 `is_synthetic=True` 确定性章节，不拼叠重叠 RAG chunks） |
| AC05 | 证据锚点与精准跳转 | **PASS** | `test_reader_foundation.py`（含 Emoji Unicode 码点偏移 + SHA-256 `excerpt_hash` 校验、不匹配/缺失安全返回）、`e2e/knowledge-center.spec.ts` |
| AC06 | 有据摘要生成与校验 | **PASS** | `test_summary_runtime.py`（`validate_summary_output` 拒绝畸形 JSON、缺引用事实与伪造 `evidence_id`；`test_suggestions` 强制 `kind="inference"`） |
| AC07 | 无模型/故障安全降级 | **PASS** | `test_security_isolation.py::test_no_chat_model_browsing_zero_llm_calls_and_extractive_fallback`（0 次 LLM 调用，原文/检索/抽取兜底均可用） |
| AC08 | 持久化后台任务生命周期 | **PASS** | `test_summary_runtime.py`（幂等入队、取消、重试、三段式释放 DB 事务）+ `rq_routes.py`（路由至 `atp_background`）；跨进程 Worker 强杀留待服务端验收 |
| AC09 | 版本失效 vs 纯向量重建 | **PASS** | `test_security_isolation.py::test_version_update_and_reparse_invalidate_but_pure_reindex_preserves` |
| AC10 | 并发源变更围栏 | **PASS** | `test_summary_runtime.py`（CAS 实时清单哈希与取消围栏阻止旧任务覆盖发布） |
| AC11 | 分层汇总与部分覆盖披露 | **PASS** | `test_summary_runtime.py`（文档级全量活跃章节分区，部分失败标记 `partial` 并披露 `coverage_processed/coverage_total` 与 `failed_units`） |
| AC12 | 审核流与版本对比 | **PASS** | `test_summary_runtime.py`（乐观锁 `409 SUMMARY_REVIEW_CONFLICT`、viewer 403、重生成不自动审批）、`test_reader_foundation.py`（双版本有界 diff） |
| AC13 | 检索直达阅读器 | **PASS** | `test_security_isolation.py`（`/search` 命中返回 `section_id`）、`e2e/knowledge-center.spec.ts`（检索调试点击「在阅读器中打开」直达阅读器） |
| AC14 | SuperAgent 安全交接 | **PASS** | `test_agent_handoff.py`（6 动作预设、viewer/tester 边界、整库拒绝、Scope Drift 检测、`knowledge_section` 解析）、`e2e/knowledge-center.spec.ts` |
| AC15 | 多租户与删除隔离 | **PASS** | `test_security_isolation.py`（跨项目 404/零泄漏、软删排除、硬删级联清理 `KnowledgeSection`/`KnowledgeSummary`、viewer 403） |
| AC16 | 安全渲染与反提示注入 | **PASS** | `test_security_isolation.py`（`<untrusted_document>` 隔离与闭合标签转义）、`e2e/knowledge-center.spec.ts`（XSS 零执行、外链图阻断占位） |
| AC17 | 有界资源与成本控制 | **PASS** | `benchmark_knowledge_center.py`（25 篇自动截断 <= 20 篇、0 LLM 预览）、`test_reader_foundation.py`（64KB 原文字节上限） |
| AC18 | Alembic 迁移兼容性 | **PASS** | `test_migration_compat.py`（2/2 PASS）、`test_alembic_revisions_and_upgrade.py`（单头、长度 27<=32、升级/降级/再升级/空库初始化） |
| AC19 | 真实浏览器全栈旅程 | **PASS** | `frontend/e2e/knowledge-center.spec.ts`（Chromium `1 passed`，`pageErrors=0`，`consoleErrors=0`） |
| AC20 | 响应式与浅/深色主题 | **PASS** | `e2e/knowledge-center.spec.ts`（1440/1024/390 视口下知识中心容器零横向溢出、抽屉切换、浅/深色切换；Firefox/WebKit 标注 `NOT RUN`） |
| AC21 | 存量 RAG 回归零退化 | **PASS** | 存量 11 个 RAG/Agent 测试 + 全仓 321 个后端 pytest 全部通过 |
| AC22 | 性能基准与部署文档 | **PASS** | `performance-results.md`、`migration-and-rollback.md`、`server-acceptance.md`（外部目标服务器项显式标为 `NOT RUN`） |

## 3. 浏览器截图证据（全部基于隔离测试夹具脱敏生成）

- `docs/v2/knowledge-center/screenshots/overview-desktop.png`
- `docs/v2/knowledge-center/screenshots/reader-three-pane.png`
- `docs/v2/knowledge-center/screenshots/reader-original-safe.png`
- `docs/v2/knowledge-center/screenshots/reader-responsive-1024.png`
- `docs/v2/knowledge-center/screenshots/settings-summary-model.png`
