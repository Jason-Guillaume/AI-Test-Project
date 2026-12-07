# AI-Test V2 统一证据信封与聚合裁决契约（C0 & C3）

本文档定义平台所有执行器写入 `TestResult.metrics_json["evidence"]` 的规范契约，以及服务端推导测试用例当前版本状态（`derived_status`）的唯一裁决规则。

---

## 1. 统一证据信封结构（`evidence-v1`）

由 `backend/app/modules/execution/evidence_adapter.py` 统一构建与读取：

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | `string` | 固定 `"evidence-v1"` |
| `project_id` | `int` | 所属项目 ID（强隔离） |
| `run_id` | `int` | 关联的 `TestRun.id` |
| `case_key` | `string` | 用例外部编号或 `TC-{id}` |
| `case_version` | `int \| null` | 执行时冻结的用例版本号（直接运行/手工运行必填） |
| `binding_id` | `int \| null` | 命中的 `TestCaseExecutionLink.id` |
| `binding_version` | `int \| null` | 执行时冻结的绑定版本号（修改绑定不追溯篡改历史） |
| `asset_type` | `string \| null` | `api_definition` / `scenario` / `web_case` / `security_scan` / `pipeline` / `automation_test` |
| `asset_id` | `int \| null` | 执行资产 ID |
| `asset_revision` | `string` | 资产修订号或提交短 SHA |
| `coverage_role` | `string` | `full` / `partial` / `unknown`（执行时冻结） |
| `is_required` | `bool` | 执行时冻结的必选标记 |
| `environment_id` | `int \| null` | 目标执行环境 ID（环境间证据严禁混用） |
| `test_identity` | `string` | 规范逻辑测试身份标识 |
| `attempt_no` | `int` | 第几次尝试（重试从 1 递增） |
| `is_final` | `bool` | 仅最终尝试计入业务裁决 |
| `executed_at` | `string` | ISO-8601 UTC 执行时间戳 |
| `provenance` | `string` | `manual` / `direct` / `label` / `code_automation` / `web_ui` / `security_scan` / `pipeline` |
| `evidence_scope` | `string` | `manual_steps` / `api_contract` / `business_scenario` / `web_ui_case` / `code_test` / `security_scan_check` / `infrastructure_pipeline` / `historical` |
| `manifest_digest` | `string` | 不可变执行清单 SHA-256 摘要 |
| `artifact_ids` | `list[int]` | 关联的受控产物 ID（截图/Playwright Trace/手工证据附件/日志） |
| `historical_unverified` | `bool` | 历史无信封且无法确定覆盖角色的旧记录标为 `true` |
| `reconciliation_conflict` | `bool` | 双流对账状态冲突或歧义匹配标为 `true` |

---

## 2. 专业执行器证据适配矩阵（C3）

| 资产类型 | 绑定能力分级 | `evidence_scope` | 覆盖上限与裁决规则 | 关键产物 |
|---|---|---|---|---|
| `api_definition` | `direct`（用例运行直接执行） | `api_contract` | 支持 `full` / `partial`；按不可变请求与断言快照执行 | 请求/响应摘要 |
| `scenario` | `direct`（用例运行直接执行） | `business_scenario` | 支持 `full` / `partial`；按步骤与变量快照执行 | 步骤执行日志 |
| `web_case` | `dedicated`（专业 Web UI 执行器） | `web_ui_case` | 真实 Playwright 执行；通过/失败均同步至绑定业务用例 | 失败截图 / Trace `artifact_ids` |
| `security_scan` | `dedicated`（专业安全扫描器） | `security_scan_check` | **强制封顶 `partial`**；扫描完成或零发现绝不自动把业务用例判为完整 `passed`；有高危/失败发现记为 `failed` | 扫描报告 / 发现明细 |
| `pipeline` | `dedicated`（本地流水线执行器） | `infrastructure_pipeline` | **强制封顶 `partial`**；仅进程退出码 0 绝不替代业务断言通过 | 合并步骤日志 / Allure 报告 |
| `automation_test` | `evidence`（代码结果证据） | `code_test` | 标签自动绑定默认 `partial`；仅经人工审核提升为 `full` 后方可支撑完整通过 | JUnit/Allure 导入批次与日志 |
| 手工用例（无自动绑定） | `manual` | `manual_steps` | 全部必选步骤按快照校验通过后方可最终 `passed` | 受控附件 `artifact_ids` |

---

## 3. 聚合裁决规则矩阵（`evidence_policy.py`）

裁决输入按 `(binding_id / provenance / asset / environment_id)` 槽位取各来源最新 `is_final=True` 证据，禁止以“任意一次通过”掩盖失败或缺失：

| 场景条件 | 推导状态 (`derived_status`) | `current_version_verified` | `needs_review` | 说明 |
|---|---|---|---|---|
| 存在任意有效证据状态为 `failed` / `error` | `failed` | `false` | 若同时存在其他槽位 `passed` 则 `has_contradiction=true, needs_review=true` | 失败与矛盾永不静默乐观取优 |
| 无失败，存在 `blocked` | `blocked` | `false` | `false` | 显式阻塞态 |
| 存在 `reconciliation_conflict=true` | `needs_reverification` | `false` | `true` | 双流对账状态不一致，必须人工复核 |
| 存在必选绑定（`is_required=true`）无当前版本通过证据 | `needs_verification` 或 `needs_reverification`（旧版本） | `false` | `true` | 替代绑定通过不可掩盖必选绑定缺失 |
| 所有有效通过证据均已过时（`case_version != current`、资产修订变更或用例在关联资产运行后升级） | `needs_reverification` | `false` | `true` | 历史记录保留在执行历史并标 `is_stale=true` |
| 仅有 `coverage_role='partial'` 通过证据（含安全扫描、仅流水线、未审核标签绑定） | `partial_evidence` | `false` | `false` | 不可计入 `verified_pass_cases` |
| 仅有历史无信封未知角色旧结果 | `historical_unverified` | `false` | `true` | 诚实标识历史口径，绝不伪装当前版本通过 |
| 满足全部必选绑定且至少 1 条当前版本有效 `full` 证据通过（且无失败/阻塞/冲突） | `passed` | `true` | `false` | 唯一可计入当前版本验证通过率的状态 |
| 无任何执行证据 | `no_evidence` | `false` | `false` | 明确区分未执行与失败 |

> **修改绑定不篡改历史**：历史 `TestResult` 携带冻结的 `coverage_role`、`binding_version`、`case_version`；事后把绑定从 `partial` 改为 `full` 或删除绑定，不会反向改写既有 `TestResult` 事实。
