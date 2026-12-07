# 发布阻断项修复架构与实现说明（D0–D4）

- **基线提交**：`43595952b0f122debd03ec6c46be2245b717d7e3`
- **工作分支**：`fix/release-blocker-remediation`
- **架构约束遵循**：保持 React 18 / Ant Design 5 / ProComponents、FastAPI、SQLAlchemy 2.x、PostgreSQL 16、Redis/RQ、Pydantic AI、Allure 2 既有架构边界；未恢复测试计划、独立套件管理、审计 UI、模型计价或 Token 配额拦截；零新增质量门禁豁免项。

## 1. D0：执行快照密文隔离与全链路脱敏（P0）

- **密文与密钥轮换基础设施**：
  - `backend/app/core/config.py` 新增 `ENCRYPTION_KEY_ID`、`ENCRYPTION_PREVIOUS_KEYS`。
  - `backend/app/core/crypto.py` 实现基于 `MultiFernet` 的主密钥 + 历史密钥解密轮换（`encrypt_payload` / `decrypt_payload` / `rotate_ciphertext`）、密钥不可用时的 `CryptoKeyError` 闭环拒放（Fail-Closed），以及服务端加盐 HMAC-SHA256 摘要 `compute_keyed_digest`（防止低熵密钥字典反推）。
- **深度递归脱敏与日志净化**：
  - `backend/app/core/redaction.py` 扩展支持嵌套字典/列表/JSON 字符串、`{"__sensitive__": true}` 标记、URL userinfo 与敏感查询参数、未知对象保守替换、以及原始/URL 编码/Base64 多形态明文擦除。
  - `backend/app/core/logging.py` 将 `RequestIdFilter` 安装到 `root`、`uvicorn.access`、`httpx`、`httpcore`，统一清洗 `httpx.URL`/`Request` 与公开分享令牌路径。
  - `backend/app/modules/test_management/services/execution_link_service.py` 对接口摘要标题调用 `redact_url(r.path)`，切断预览与绑定列表路径泄漏。
- **双投影执行清单与受限解密**：
  - 新增 `backend/app/modules/execution/snapshot_service.py` 管理加密持久化表 `execution_snapshots`（含 `create_execution_snapshot`、`resolve_authorized_snapshot`、`rotate_snapshot_key`、`revoke_snapshot` 及只读干跑盘点 `inventory_legacy_manifests`）。
  - 新增 `backend/app/modules/test_management/services/execution_snapshot_builder.py` 与改造 `execution_manifest.py`：拆分为公开脱敏投影 `manifest-v2`（仅落 `TestRun.summary_json` / `Job.payload` / 预览 / 报告）与加密可执行快照 `exec-snapshot-v1`（仅 Worker 凭组织/项目/运行/作业四元组授权解密）。
  - `backend/app/modules/api_testing/template_renderer.py` 与 `http_executor.py`：跨项目或已吊销凭据在发起任何出站请求前直接失败关闭（`403 CREDENTIAL_UNAVAILABLE`），异常与响应摘要同步擦除敏感值。
  - 新增项目管理员只读干跑盘点接口 `GET /api/v1/projects/{project_id}/case-runs/legacy-manifest-inventory`，仅输出疑似遗留运行/作业 ID 与清理建议，绝不回显明文或自动改动历史数据。

## 2. D1：配置版本指纹与全维度运行前围栏（P0）

- **规范配置版本**：`effective_config_version` 统一涵盖环境完整配置指纹（`base_url`、`headers`、`variables`、`is_production`）、引用凭据版本指纹、目标用例/绑定/接口/场景及其嵌套 `setup_steps`/`steps`/`teardown_steps` 引用的全部接口定义版本。
- **Worker 运行前强围栏**：
  - 新增 `backend/app/modules/test_management/services/case_run_fence.py` 与 `case_run_finalizer.py`，重构 `case_run_executor.py`、`scenario_runner.py`、`scenario_service.py`。
  - Worker 严禁回退读取在线可变对象或 `resolve_env_context`，必须仅解密 `ExecutionSnapshot` 并在每次外部请求前复核：项目与作业归属、环境完整配置修订、非生产到生产环境的静默提升禁令、凭据有效性与同项目归属、活动用例与绑定、接口及嵌套场景步骤接口的存在性与版本一致性。
  - 检测到任何漂移即刻零出站 I/O 阻断（`status="blocked"`），记录 `intended_config_version`、`observed_config_version` 与明确中文 `block_reason`；旧版不可验证清单（无加密快照）直接拒放并要求重新预览确认。
- **双模式重跑守卫**：`case_run_rerun.py` 对 `original_manifest` 仅在源运行存在可验证加密快照且当前环境/生产策略未漂移时克隆快照执行；`current_version` 强制重新预览携带有效 `preview_digest`。

## 3. D2：分环境证据分区与版本化证据历史（P0）

- 新增 `TestCaseEvidenceReview` 模型（`backend/app/modules/test_management/asset_models.py`），记录显式授权复核的原因、关联结果 ID、绑定版本与资产修订号。
- `backend/app/modules/test_management/services/evidence_policy.py` 引入 `EnvironmentVerdict`：裁决前严格按环境键（`env:<id>` 与独立 `env:unknown`）分区评估每个环境的必选/替代/覆盖完整性；未知环境独立分桶且绝不可替代命名环境背书；汇总态绝不跨环境拼凑通过。
- `backend/app/modules/test_management/services/evidence_collector.py` 与 `case_evidence_service.py` 严格核对绑定存在性、绑定版本、用例版本、资产可用性与修订号；`PATCH /execution-links/{id}` 或代码自动化资产修订变化后不再静默沿用旧通过结果，仅在存在匹配版本的显式 `TestCaseEvidenceReview` 复核记录后放行。
- `automation_reconcile_service.py` 与前端 `AutomationReconcileModal.tsx`、`CaseExecutionHistoryPanel.tsx` 同步支持显式复核原因与分环境独立结论展示，保持用例列表、详情、需求覆盖率与报告结论口径一致。

## 4. D3：手工修订不可变报告版本与失败可恢复发布（P1）

- 新增 `backend/app/modules/reports/report_revision_service.py` 与 `backend/app/modules/test_management/services/manual_result_service.py`，重构 `report_service.py`、`report_share_service.py`、`run_service.py`。
- `reports` 表新增 `revision_no`、`is_current`、`supersedes_report_id`、`publication_status`、`amendment_reason`、`amended_at`、`snapshot_json`，将原有每运行单报告唯一索引替换为部分唯一索引 `uq_reports_case_run_current`（每运行仅一个当前修订）与 `uq_reports_run_revision`（运行 + 修订号唯一）；`test_runs` 新增 `current_report_id` 与 `amended_at`。
- `amend_manual_result` 校验授权、修订原因及双重乐观锁（`expected_version`、`expected_run_version`），保留原始 `TestRun.finished_at` 不变并单独记录 `amended_at`，仅基于 `is_final=True` 重算汇总指标，在同一事务内生成新的不可变 `Report` 修订（`revision_no + 1`）并更新 `current_report_id`。
- `get_report_detail` 与 `get_public_report` 均读取各自修订固化的 `snapshot_json`（历史报告与历史公开分享链接永久保持发布时的原始结论，不受后续修订污染）。
- 新增 `POST /api/v1/projects/{project_id}/reports/{report_id}/retry-publish`，支持对 `pending`/`failed` 发布状态的幂等重试恢复；前端 `ReportsPage.tsx` 与 `PublicReportSharePage.tsx` 清晰标识 `v{n} 当前` / `v{n} 历史修订` 与失败重试入口。

## 5. D4：强制预览确认、原子幂等与 Worker 所有权围栏（P1 / Gate）

- **强制预览确认**：`case_run_service.py` 对包含自动执行目标的启动请求强制要求有效 `preview_digest`（或授权 `approved_intent_digest`），缺失或过期分别返回 `422 PREVIEW_DIGEST_REQUIRED` / `409 PREVIEW_STALE` 并附带最新安全预览。
- **数据库级原子幂等**：`test_runs` 新增 `intent_digest`；先按 `(project_id, run_type, import_idempotency_key)` 核对既有运行（优先于预览陈旧校验，确保 HTTP 响应丢失且在线资产随后变更后的同键重试仍幂等返回原运行），并校验 `intent_digest` 一致性（意图篡改返回 `409 IDEMPOTENCY_CONFLICT`），结合子事务 `begin_nested()` 捕获唯一键冲突彻底杜绝并发双发。
- **Worker 所有权令牌与非幂等崩溃保护**：
  - `jobs` 新增 `claim_token`；新增 `execution_operation_claims` 表持久化每步外部操作状态（`claimed` / `dispatched` / `committed` / `blocked` / `ambiguous_unknown`）。
  - `engine.py`、`engine_context.py`、`job_recovery.py` 与 `case_run_executor.py` 在心跳、事件写入、出站前落盘、结果提交与完结全链路校验 `(job_id, attempt_no, claim_token)` 所有权；租约超时恢复会立即作废旧 `claim_token`，并对已发出外部副作用的非幂等操作标记 `ambiguous_unknown` + `requires_reconciliation=True`，严禁盲目重发。

## 6. 前端与 OpenAPI 契约同步

- 已通过 `npm run gen:api` 重新导出 `frontend/openapi.json` 与 `frontend/src/api/schema.d.ts`。
- 前端更新文件均满足物理行数与 ESLint 零警告门禁：
  - `CaseRunPreviewModal.tsx`（212 行）：展示清单摘要、配置版本、脱敏隔离标识、环境安全确认与陈旧预览刷新提示；
  - `CaseRunDrawer.tsx`（236 行）：展示锁定版本/修订时间/当前报告引用、围栏阻断与待对账标识、`current_version` 重跑前自动刷新预览；
  - `CaseExecutionHistoryPanel.tsx`（164 行）：展示分环境独立裁决标签与提示；
  - `AutomationReconcileModal.tsx`（197 行）：显式传递复核说明；
  - `ReportsPage.tsx`（280 行）与 `PublicReportSharePage.tsx`（52 行）：展示修订徽标、历史只读提示、不可变详情快照与失败发布重试按钮。
