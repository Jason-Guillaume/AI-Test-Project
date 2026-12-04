# 测试验证报告与性能基准（U7）

- **验证分支**：`feature/platform-usability-completeness`
- **隔离测试库**：`postgresql+psycopg://***@127.0.0.1:5433/testplatform_v2_test`（全程未触碰开发/生产数据库）
- **状态口径**：`PASS` / `FAIL` / `BLOCKED` / `NOT TESTED` / `NOT APPLICABLE`

---

## 1. 本地工程质量门禁与构建汇总

| 检查项 | 执行命令 | 结果 | 详情摘要 |
| --- | --- | --- | --- |
| 1. Ruff 静态检查与圈复杂度 | `python3 scripts/quality_gate.py` | **PASS** | All checks passed (C901 <= 15) |
| 2. Import Linter 架构边界 | `python3 scripts/quality_gate.py` | **PASS** | 3 kept, 0 broken |
| 3. 前后端循环依赖检查 | `python3 scripts/quality_gate.py` | **PASS** | 后端 15 模块、前端 166 节点零环路 |
| 4. 命名、行数、函数长度与豁免 | `python3 scripts/quality_gate.py` | **PASS** | 全部页面 <= 300 行、组件 <= 250 行、Python <= 400 行 |
| 5. 语法与失效导入检查 | `python3 scripts/quality_gate.py` | **PASS** | 全仓库通过 |
| 6. 禁止依赖与许可证台账 | `python3 scripts/quality_gate.py` | **PASS** | 零违禁依赖与许可证风险 |
| 7. OpenAPI 前后端契约一致性 | `python3 scripts/quality_gate.py` | **PASS** | `frontend/openapi.json` 与 `schema.d.ts` 完全同步 |
| 8. 前端 TS / ESLint / Vitest | `python3 scripts/quality_gate.py` | **PASS** | 零类型/Lint 错误，单测全过 |
| 9. Alembic 升降级回环 | `python3 scripts/quality_gate.py` | **PASS** | 单一 head、空库 `upgrade -> downgrade -> upgrade` 全过 |
| 10. 后端全量 pytest（123 项） | `pytest` + 偶发项复测 | **PASS（含 1 项并发抖动复测通过）** | 首次与 Vite 构建并行时 `122/123` 通过（`test_scheduled_ci_git_and_allure.py` 排队超时）；单独复测 `test_scheduled_ci_git_and_allure.py` `2/2 PASS (35.05s)`；新增 `test_platform_usability_contracts.py` `7/7 PASS` |
| 11. 前端生产构建 | `cd frontend && npm run build` | **PASS** | `tsc -b && vite build`，`4211 modules transformed`，耗时 `1.21s` |

---

## 2. 新增后端契约与安全测试明细（`backend/tests/test_platform_usability_contracts.py`）

| 测试用例 | 覆盖范围 | 结果 |
| --- | --- | --- |
| `test_u1_audit_route_retired_and_internal_audit_retained` | `/api/v1/audit-logs` 返回 404；概览无 `recent_audits`；内部 `audit_logs` 持续写入 | **PASS** |
| `test_u2_api_import_validation_bounds_and_fingerprint_drift` | 畸形 cURL 400、超 5MB 413、预览零写入、Viewer 403、过期指纹 409 | **PASS** |
| `test_u2_api_import_safe_skip_overwrite_and_redacted_export` | 默认 `skip` 不覆盖、显式 `overwrite` 更新、OpenAPI 导出剥离 `Authorization` | **PASS** |
| `test_u2_case_native_xlsx_lossless_roundtrip_and_formula_safety` | 原生双表 XLSX 无损往返、零 `<f>` 标签、保留 `=SUM(A1:A2)` 与单步预期/数据引用、嵌套套件重建、`review_status` 重置 `draft` | **PASS** |
| `test_u2_case_legacy_xlsx_and_security_rejections` | 模板下载、拒绝 `.xls` 与坏归档、多工作表选择、旧单表不污染单步预期 | **PASS** |
| `test_u3_scale_pagination_archived_cases_tree_counts_and_sql_budget` | 125 条接口真 SQL 分页末条可达、SQL 计数控制、树循环拦截、批量移动、`archived_only=true` 精准返回归档用例 | **PASS** |
| `test_u4_scenario_optimistic_lock_and_defect_share_review` | 场景 `expected_version` 409 乐观锁、缺陷外部分享提交与内部审核回写（规范化为「已修复」） | **PASS** |

---

## 3. Playwright 实浏览器 E2E 测试明细（Chromium `chromium-1255`）

| 套件 / 用例 | 覆盖场景 | 耗时 | 结果 |
| --- | --- | --- | --- |
| `e2e/p1-smoke.spec.ts` | 管理概览健康态、`/admin/audit-logs` 重定向与提示、退出登录、非管理员后台权限拦截（UX-06 / UX-07） | `7.9s` | **PASS** |
| `e2e/platform-usability.spec.ts` #1 | 审计下线校验 + 接口文件上传导入向导 + 预览零写入 + 确认导入 + 可视化 Key-Value/JSON 切换（UX-01 / UX-07） | `12.4s` | **PASS** |
| `e2e/platform-usability.spec.ts` #2 | 嵌套套件 + 原生双表 XLSX 真实浏览器下载 + 跨项目往返导入 + 数据库无损步骤与公式字面量断言（UX-02 / UX-03） | `9.9s` | **PASS** |
| `e2e/platform-usability.spec.ts` #3 | 105 条接口 + `RemoteResourceSelect` 检索第 105 条 + 场景原地保存 `v1→v2` + 缺陷分享外部反馈审核回写 + 本地流水线弹窗一站式新建并绑定 Git 凭据（UX-04 / UX-05） | `11.4s` | **PASS** |
| `e2e/platform-usability.spec.ts` #4 | `1024/1280/1440/1920` 视口响应式 + 报告/知识库/AI 工作台非回归 + 暗黑主题切换（UX-09 / UX-10） | `13.6s` | **PASS** |
| Firefox / WebKit E2E | 本机未安装 Firefox/WebKit 浏览器二进制 | — | **NOT TESTED** |

---

## 4. 规模分页与 SQL 性能实测对比（20 条 vs 200 条）

在本地隔离 PostgreSQL 测试库实测（`TestClient` + SQLAlchemy `before_cursor_execute` 计数，含鉴权查询）：

| 接口场景 | 数据规模 = 20 条 | 数据规模 = 200 条 | 扩展性结论 |
| --- | --- | --- | --- |
| `GET /apis?page=1&page_size=20` | `5 SQL` / `17.16 ms` | `5 SQL` / `14.65 ms` | $O(1)$ 恒定 SQL 数，无 N+1 |
| `GET /apis?page=last&page_size=20` | `5 SQL` / `13.08 ms` | `5 SQL` / `11.49 ms` | 末页直达无退化（改造前 >100 条不可达） |
| `GET /test-cases?page=1&page_size=20` | `5 SQL` / `14.59 ms` | `5 SQL` / `12.26 ms` | 恒定 5 SQL，延迟稳定 |
| `GET /api-collections/tree` | `5 SQL` / `10.78 ms` | `5 SQL` / `10.89 ms` | 单次 `GROUP BY` 计数，随规模无增长 |
| 批量导入 200 条接口 / 200 条用例 | — | `626.7 ms` / `456.7 ms` | 亚秒级完成入库 |

---

## 5. 改造前后对比截图证据清单（`docs/v2/platform-usability/screenshots/`）

- **改造前（5 张）**：`before-admin-overview-audit.png`、`before-audit-logs-page.png`、`before-api-import-text-only.png`、`before-test-cases-page.png`、`before-scenarios-save-as-only.png`
- **改造后（8 张）**：`after-admin-overview.png`、`after-api-import-wizard.png`、`after-api-workbench-visual.png`、`after-dark-mode-api-workbench.png`、`after-defects-share-review.png`、`after-scenarios-save-undo.png`、`after-test-cases-import-wizard.png`、`after-test-cases-nested-export.png`
