# AI-Test V2 执行可信度与资产追溯优化实现总览（C0–C7）

- **目标分支**：`rebuild/v2`
- **基线提交**：`7dcb9d461e3e662af0a7a4daf73d709fa8b714cd`
- **架构原则**：严格复用模块化单体架构与唯一执行协议（`Job / TestRun / TestResult / Artifact`）、PostgreSQL 16、SQLAlchemy 2.x、Alembic、RQ、Allure 2、React 18 + Ant Design 5 + React Query；**绝不恢复已下线的测试计划、独立套件管理页或审计日志产品页**，零新增违禁依赖（无 LangGraph / AI 评测 / 外部 CI）。

---

## 1. 阶段提交映射（C0–C6）

| 阶段 | 提交摘要 | 核心交付内容 | 主要代码入口 |
|---|---|---|---|
| **C0 (P0)** | `37dde6e` | 统一 `evidence-v1` 证据信封、中心化裁决策略（必选/替代、过时版本、矛盾保留、部分覆盖防误判）及增量可逆 Alembic 迁移 `add_execution_integrity` | `backend/app/modules/execution/evidence_adapter.py`<br>`backend/app/modules/test_management/services/evidence_policy.py`<br>`backend/app/modules/test_management/services/evidence_collector.py`<br>`backend/alembic/versions/add_execution_integrity_and_traceability.py` |
| **C1 (P0)** | `5246eec` | 规范不可变执行清单 `manifest-v1`、SHA-256 `preview_digest` 防漂移（409 返回 `fresh_preview`）、操作者作用域幂等键与载荷冲突 409、生产/无环境确认策略、Worker 仅按快照执行与请求前状态围栏 | `backend/app/modules/test_management/services/execution_manifest.py`<br>`backend/app/modules/test_management/services/case_selection.py`<br>`backend/app/modules/test_management/services/case_run_service.py`<br>`backend/app/modules/test_management/services/case_run_executor.py`<br>`frontend/src/domains/test-management/components/CaseRunPreviewModal.tsx` |
| **C2 (P0)** | `e599576` | 手工结果按不可变步骤快照强校验（索引/唯一/必选/零步观察/跳过原因）、草稿 vs 最终提交、乐观锁 `expected_version`、已完成运行的不可变授权修订（`POST .../amend`）、受控附件上传与 PostgreSQL `FOR UPDATE` + 部分唯一索引并发原子完结 | `backend/app/modules/test_management/services/manual_result_validator.py`<br>`backend/app/modules/test_management/services/case_run_service.py`<br>`backend/app/modules/test_management/services/case_run_executor.py`<br>`frontend/src/domains/test-management/components/ManualResultModal.tsx` |
| **C3 (P1)** | `932d33d` | Web UI（Playwright 真实产物）、安全扫描（封顶 `partial` 绝不自动通过业务用例）、本地流水线（封顶 `partial`）统一接入 `evidence-v1` 证据信封；绑定能力分级（`direct`/`dedicated`/`evidence`）、归档/退役资产拦截与 `returnTo` 上下文返回导航 | `backend/app/modules/web_testing/execution_service.py`<br>`backend/app/modules/security_testing/scan_executor.py`<br>`backend/app/modules/automation/result_archiver.py`<br>`frontend/src/domains/test-management/components/CaseExecutionLinksPanel.tsx` |
| **C4 (P1)** | `fb850a1` | 修复流水线双格式漏采 Bug（同时收集 JUnit XML 与 Allure JSON）、确定性双流对账引擎（保留 Allure `case_key` 零双计、分片/浏览器隔离、状态冲突标 `reconciliation_conflict`）、解析限额与 `begin_nested()` 资产同步异常隔离（报告/飞书投递不受影响） | `backend/app/modules/test_management/services/result_reconciler.py`<br>`backend/app/modules/test_management/services/automation_result_parser.py`<br>`backend/app/modules/automation/step_executor.py`<br>`backend/app/modules/automation/reporters.py` |
| **C5 (P1)** | `b1aec8d` | 代码自动化稳定资产身份 `(project_id, source_key, framework, canonical_key, parameter_key)`（基于 `repo:<id>` / `local_project:<id>`）、并发安全入库、载荷冲突 409 与 `allow_amendment` 修订批次、无歧义 `case_key` 映射（重复/歧义/归档入待对账队列、自动标签绑定默认 `partial` 须审核提升）、遗留 `pipeline:<id>` 干跑分析与事务归并及对账弹窗 | `backend/app/modules/test_management/services/automation_ingest_service.py`<br>`backend/app/modules/test_management/services/automation_reconcile_service.py`<br>`frontend/src/domains/test-management/components/AutomationTestsPanel.tsx`<br>`frontend/src/domains/test-management/components/AutomationReconcileModal.tsx` |
| **C6 (P1)** | `add7ebc` | 统一需求覆盖率与当前版本执行覆盖率至 C0 裁决器（排除已删/已归档用例、分母为 0 返回 `null` 前台显示 `N/A`、支持环境筛选）、失败重跑双模式（`original_manifest` 原不可变清单 vs `current_version` 当前最新版本）、需求→用例→运行端到端追溯深链与 XLSX 冲突 `requirement_key` 明确警告 | `backend/app/modules/test_management/services/requirement_coverage_service.py`<br>`backend/app/modules/test_management/services/case_run_rerun.py`<br>`backend/app/modules/test_management/services/import_confirm_service.py`<br>`frontend/src/domains/test-management/components/RequirementCoverageBar.tsx`<br>`frontend/src/domains/test-management/components/CaseRunDrawer.tsx` |
| **C7 (Gate)** | 本阶段 | 修复浏览器实测发现的 `ExecutionRecordsPage` 首次挂载清 `?run_id=` 问题；完成全量 10 项门禁回归、4 场景 Alembic 迁移矩阵校验、Playwright Chromium 9 场景端到端验收与完整交付文档闭环 | `frontend/src/domains/reports/pages/ExecutionRecordsPage.tsx`<br>`docs/v2/execution-integrity/*` |

---

## 2. 关键架构决策与工程纪律

1. **单一裁决事实源（Single Verdict Authority）**：`CaseEvidenceService` 与 `RequirementCoverageService` 全部委托至 `evidence_collector.evaluate_cases_verdicts` + `evidence_policy.evaluate_case_verdict`，杜绝前端各自拼状态或需求页/用例页口径不一致。
2. **文件体量与复杂度受控**：严格满足项目 `docs/coding-conventions.md` 与 `scoped-engineering` 约束——所有新增与修改 Python 业务文件 <= 400 行、单函数 <= 80 行、Ruff `C901` <= 15；所有 React 页面 <= 300 行、组件 <= 250 行；零豁免项、零前后端循环依赖、Import Linter 3/3 架构契约保持。
3. **非回归红线核验**：
   - 已核查 `fd140be` 变更范围，未恢复任何模型定价、成本限额或 Token 配额拦截逻辑；
   - 维持 `pydantic-ai-slim` 唯一 Agent 框架与 RAG 知识库权限交集严格拒绝（`test_agent_knowledge_scope.py` 全通过）；
   - 测试计划 UI/API/工具与审计日志产品 UI 保持下线状态，历史 `plan_id` 运行仍可只读溯源。
