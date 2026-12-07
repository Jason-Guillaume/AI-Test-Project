# 本地验证与测试结果报告（G1–G7）

- **基线提交**：`rebuild/v2 @ 43595952b0f122debd03ec6c46be2245b717d7e3`
- **已验证代码提交 SHA**：`138ea51be1816addde3ff9564b1b0a5a306d9261`（分支 `fix/release-blocker-remediation`）
- **验证数据库**：本地隔离测试库 `postgresql+psycopg://atp_v2:***@127.0.0.1:5433/testplatform_v2_test`
- **测试声明**：全部命令均在本工作区真实执行，未伪造任何通过项；本地缺失的外部/浏览器能力已明确标注 `NOT TESTED`。

## 1. 全仓本地工程质量门禁（10/10 PASS）

执行命令：
```sh
DATABASE_URL=postgresql+psycopg://atp_v2:***@127.0.0.1:5433/testplatform_v2_test python3 scripts/quality_gate.py
```

| 序号 | 门禁项 | 结果 | 实测输出摘要 |
|---:|---|---|---|
| 1 | Ruff 静态检查与复杂度（C901 <= 15） | **PASS** | `All checks passed!` |
| 2 | Import Linter 架构边界 | **PASS** | `Contracts: 3 kept, 0 broken.` |
| 3 | 前后端循环依赖检查 | **PASS** | 后端模块 15 个，前端节点 184 个，零环依赖 |
| 4 | 命名、行数、函数长度与豁免校验 | **PASS** | 全部通过，零新增豁免项 |
| 5 | 语法与失效导入检查 | **PASS** | 全仓库 Python 语法与失效导入检查通过 |
| 6 | 禁止依赖与许可证台账 | **PASS** | 零 `langgraph`/`jiwer`/`funasr`/外部 CI 依赖 |
| 7 | 前后端 OpenAPI 契约一致性 | **PASS** | `frontend/openapi.json` 与后端实时导出的 Schema 完全一致 |
| 8 | 前端 TS / ESLint / 单测 | **PASS** | `tsc -b --noEmit`、`eslint src --max-warnings=0`、`node --test`（5/5 pass）全部通过 |
| 9 | Alembic 升降级与空库初始化 | **PASS** | 单一 HEAD `harden_execution_security`，空库初始化与 `upgrade/downgrade/re-upgrade` 全通过 |
| 10 | 后端 `pytest` 全量回归 | **PASS** | **`173 passed, 0 failed, 4 warnings in 659.06s (0:10:59)`** |

## 2. 前端生产构建检查

执行命令：
```sh
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```
- **结果**：**PASS**（`tsc -b --noEmit` 0 错误、`eslint --max-warnings=0` 0 警告、`node --test` 5/5 通过、`vite build` 1.00s 构建成功产出 `frontend/dist`）。

## 3. G1–G5 发布阻断专项测试矩阵（11/11 PASS）

执行命令：
```sh
cd backend && DATABASE_URL=postgresql+psycopg://atp_v2:***@127.0.0.1:5433/testplatform_v2_test .venv/bin/python -m pytest \
  tests/test_execution_secret_isolation.py \
  tests/test_execution_config_fencing.py \
  tests/test_evidence_history_isolation.py \
  tests/test_report_revisions_and_recovery.py -v
```
- **总计**：**`11 passed, 0 failed in 33.60s`**

| 门禁 | 测试文件与用例 | 核心验证断言 | 结果 |
|---|---|---|---|
| **G1 (D0)** | `test_execution_secret_isolation.py::test_canary_secrets_absent_from_all_public_surfaces_and_exact_request_executed` | 8 个金丝雀敏感值（环境头、URL userinfo/查询参数、请求头、查询参数、嵌套体、测试数据、场景参数/覆盖头）在预览、Run/Job/Event/Result/Report/公开分享/快照密文/`httpx` 日志共 14 个面零泄漏，且授权靶机收到完全一致原始请求；干跑盘点不回显敏感值。 | **PASS** |
| **G1 (D0)** | `test_execution_secret_isolation.py::test_cross_project_and_revoked_credential_blocked_before_io` | 跨项目凭据与已吊销凭据在任何出站请求前即刻阻断（零出站 I/O）。 | **PASS** |
| **G1 (D0)** | `test_execution_secret_isolation.py::test_snapshot_key_rotation_malformed_and_unavailable_key` | `MultiFernet` 主/旧密钥轮换重加密成功，畸形密文与缺失密钥均失败关闭。 | **PASS** |
| **G2 (D1)** | `test_execution_config_fencing.py::test_env_header_variable_production_and_credential_mutations_block_with_zero_io` | 入队后篡改环境请求头、变量、切换 `is_production=True`、更新凭据，Worker 均零出站 I/O 阻断并记录 `intended_config_version` / `observed_config_version` / `block_reason`。 | **PASS** |
| **G2 (D1)** | `test_execution_config_fencing.py::test_nested_scenario_deletion_legacy_manifest_and_rerun_guards` | 嵌套场景步骤（含 setup/teardown）接口删除或版本漂移阻断执行；旧版无加密快照清单拒绝静默执行；`original_manifest` 与 `current_version` 重跑守卫均生效。 | **PASS** |
| **G3 (D2)** | `test_evidence_history_isolation.py::test_mixed_environment_never_synthesizes_pass_and_coverage_agrees` | `test` 与 `preprod` 各自通过一个必选绑定绝不拼凑为整体通过；用例列表、用例详情历史与需求覆盖率结论完全一致。 | **PASS** |
| **G3 (D2)** | `test_evidence_history_isolation.py::test_binding_delete_revision_and_code_link_no_silent_promotion` | 绑定删除、修改绑定版本、用例/资产修订及代码自动化资产变更后均不静默沿用旧通过，需经显式版本化 `TestCaseEvidenceReview` 复核才恢复认证。 | **PASS** |
| **G3 (D2)** | `test_evidence_history_isolation.py::test_unknown_environment_cannot_certify_named_environment_and_contradiction_fails` | 未知环境独立分桶且不可替代命名环境背书；同环境矛盾证据严格触发矛盾复核状态。 | **PASS** |
| **G4 (D3)** | `test_report_revisions_and_recovery.py::test_manual_amendment_creates_immutable_report_revision_and_preserves_original_share` | 手工修订在同一事务生成不可变 `v2` 报告，保留原 `finished_at` 与独立 `amended_at`，历史 `v1` 报告与原公开分享链接永久保持原始 `failed` 内容；失败发布支持 `/retry-publish` 幂等恢复。 | **PASS** |
| **G5 (D4)** | `test_report_revisions_and_recovery.py::test_mandatory_confirmation_concurrent_idempotency_and_post_mutation_replay` | 缺省 `preview_digest` 返回 `422`；并发同幂等键仅创建 1 条 Run/Job；同键篡改意图返回 `409`；丢失响应且在线资产修改后重放原请求仍幂等返回原 Run。 | **PASS** |
| **G5 (D4)** | `test_report_revisions_and_recovery.py::test_worker_crash_recovery_and_stale_worker_ownership_fence` | 租约过期回收立即使旧 `claim_token` 失效，迟到 Worker 无法继续派发/提交，已发出外部副作用的非幂等操作落盘 `ambiguous_unknown` + `requires_reconciliation=True` 且不盲目重试。 | **PASS** |

## 4. G6 迁移矩阵与真实浏览器端到端回归

1. **带历史数据迁移与回滚矩阵**：详见 [`migration-and-rollback.md`](migration-and-rollback.md)，空库初始化、9 张历史表升级前后 SHA-256 零漂移、`current_report_id` 回填、遗留明文干跑盘点、单修订零损降级/二次升级往返、以及多修订降级唯一约束守卫全部 **PASS**。
2. **真实浏览器回归（Chromium 156.0.8078.4 + `frontend/dist` 生产产物 + 隔离后端）**：
   - 登录、测试资产脱敏预览弹窗（`敏感参数已脱敏隔离`、`配置版本`、DOM 零金丝雀）、启动运行与执行抽屉、多环境独立裁决面板（`测试环境 test` / `预发环境 preprod`）、报告中心多修订列表与 `v2` 详情抽屉、匿名访问 `v1` 历史公开分享页、以及核心路由冒烟（`execution-records` / `api-testing` / `scenarios`）**7/7 PASS**；
   - 运行期观测：**0 控制台错误、0 页面异常、0 HTTP 5xx**；
   - 脱敏截图已落盘至 `docs/v2/release-remediation/screenshots/`：
     - `redacted-preview-modal.png`
     - `case-run-drawer.png`
     - `per-env-evidence-verdicts.png`
     - `report-revisions.png`
     - `public-share-revision-immutable.png`
3. **跨浏览器局限如实披露**：
   - **Firefox**：**`NOT TESTED`**（本地 Playwright 缓存缺失 `firefox-1555` 二进制，已移交 [`server-handoff.md`](server-handoff.md) 在验收机补测）。
   - **WebKit**：**`NOT TESTED`**（本地 Playwright 缓存缺失 `webkit-2370` 二进制，已移交 [`server-handoff.md`](server-handoff.md) 在验收机补测）。

## 5. G7 既有能力无回归核验

全量 173 项 `pytest` 中包含以下核心非回归测试套件，全部 **PASS**：
- `test_scheduled_ci_git_and_allure.py`（定时 CI、Git 追踪、Allure 发布与飞书通知）
- `test_allure_junit_reconciliation.py`（Allure / JUnit 结果导入与对账）
- `test_stable_automation_identity.py`（代码自动化资产稳定身份与重命名追踪）
- `test_agent_knowledge_scope.py`（SuperAgent 与知识库作用域）
- `test_business_scenarios.py`、`test_testing_workflows.py`、`test_case_runs_and_execution_sets.py`、`test_evidence_verdicts.py`、`test_immutable_execution_intent.py`、`test_platform_governance_security.py`、`test_foundation_auth.py`
