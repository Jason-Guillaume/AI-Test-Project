# AI-Test V2 双流结果对账与代码自动化稳定身份规范（C4 & C5）

本文档说明本地流水线与手动上传中 **Allure + JUnit 双流确定性对账规则**、**稳定测试资产身份模型**、**冲突安全摄入机制** 以及 **遗留 `pipeline:<id>` 资产迁移方案**。

---

## 1. Allure / JUnit 双流采集与确定性对账（C4）

### 1.1 修复双流漏采
- 修复 `backend/app/modules/automation/step_executor.py:collect_step_reports` 中原 `if not spec.junit_xml_paths:` 导致的 Allure 跳过缺陷，现同一流水线步骤若同时产出 `--junitxml` 与 `--alluredir`，双流均会被采集并传入对账器。
- 解析器 `automation/reporters.py` 强制单文件/总量上限与畸形 XML/JSON 容错诊断，单文件损坏不中断其余结果解析。

### 1.2 确定性对账策略（`result_reconciler.py`）
1. **分片与环境隔离**：所有待对账记录携带 `step_key`、`shard_id` 与参数签名（`parameter_key`），不同分片或浏览器变体永不错误合并。
2. **精确匹配优先（绝不按仅展示名猜测合并）**：
   - 将 JUnit `classname + name` 与 Allure `fullName + package + parameters` 归一化至同一规范身份键 `(normalized_identity, parameter_key, step_key, shard_id)`；
   - 仅当 1:1 唯一匹配或同次数尝试对齐时合并为 1 条逻辑尝试，**完整保留 Allure 的 `case_key` 标签、附件线索与完整元数据**，杜绝 JUnit + Allure 双倍计数。
3. **状态冲突与歧义保护**：
   - 若双流匹配到同一逻辑测试但结论冲突（如 JUnit 为 `passed` 而 Allure 为 `failed`），**不静默取通过**，保留失败优先结论并设置 `reconciliation_conflict=True` 与 `reconciliation_note`，触发用例裁决进入 `needs_reverification` 人工复核；
   - 若检测到多对多歧义，拒绝猜测合并并在 `reconciliation_json` 中显式输出诊断计数。
4. **资产同步异常隔离**：
   - `automation/result_archiver.py` 将代码资产写入包裹在 `db.begin_nested()` 保存点中；若资产同步阶段发生异常，保存点回滚并记录 `asset_sync_error`，**Allure 2 报告版本发布与飞书通知投递不受阻断**。

---

## 2. 代码自动化稳定资产身份（C5）

### 2.1 身份键定义
数据库唯一约束 `uq_automation_test_identity_v2`：
```text
(project_id, source_key, framework, canonical_key, parameter_key)
```
- **排除易变维度**：不包含 `branch`、`git_sha` 或临时 `pipeline:<id>`；
- **稳定来源 `source_key` 解析优先级**（`_resolve_pipeline_source_identity`）：
  1. 流水线绑定远端仓库 → `repo:<repository_id>`（并落库 `source_repo_id`）
  2. 流水线绑定授权本地项目 → `local_project:<local_project_id>`（并落库 `source_local_project_id`）
  3. 仅无仓库/无本地项目绑定时兜底 `pipeline:<pipeline_id>`
- **结果**：同一仓库下的 `smoke` 与 `full` 两条流水线跑同一测试函数 → **1 条逻辑资产，2 条运行历史**；不同仓库的同名测试 → **2 条独立逻辑资产**。

### 2.2 冲突安全并发摄入与修订批次
数据库唯一约束 `uq_automation_ingestion_run_scope`：
```text
(project_id, source_key, run_identity, amendment_no)
```
- **相同校验和重放**（含并发请求）：捕获 `IntegrityError` 后回查已提交台账，返回 `deduplicated=True` 与原 `run_id`，**零 500、零重复运行**；
- **相同 `(source_key, run_identity)` 但载荷校验和变更**：默认返回 `409 INGESTION_PAYLOAD_CONFLICT` 拒绝静默覆盖；
- **显式修订**：仅当调用方传入 `allow_amendment=true` 时创建 `amendment_no + 1` 新批次并保留历史批次。

---

## 3. 冲突安全 `case_key` 映射与人工审核提升

- `automation_ingest_service.py:_resolve_single_key` 仅匹配当前项目**未删除且未归档**用例：
  - `duplicate_external_id`：两条及以上活跃用例共享同一 `external_id` → 入 `unresolved` 队列，绝不随机绑定；
  - `tc_id_ambiguity`：某用例 ID 为 `N` 且另一用例 `external_id` 为 `TC-N` → 入 `unresolved` 队列；
  - `archived_case`：目标用例已归档 → 入 `unresolved` 队列；
  - `not_found`：项目内不存在对应编号 → 入 `unresolved` 队列。
- **默认保守角色**：所有经 `case_key` 标签自动创建的 `TestCaseExecutionLink` 默认写入 `coverage_role='partial'`，标记为 `mapped_partial_review`；用户可在「执行记录 → 代码自动化资产 → 标签审核 / 遗留归并」弹窗（`GET /automation-tests/label-links` + `POST /automation-tests/bulk-review-links`）人工勾选后显式提升为 `full`。

---

## 4. 遗留 `pipeline:<id>` 资产干跑归并

提供接口 `POST /api/v1/projects/{project_id}/automation-tests/reconcile-legacy?dry_run=true|false`：
1. **干跑预览（`dry_run=true`）**：扫描当前项目所有活跃的 `pipeline:<id>` 资产，按所属流水线绑定的 `repository_id` / `local_project_id` 分类输出：
   - `proposed_merges`：目标 `repo:<id>` 资产已存在，归并后旧资产标记 `renamed` + `alias_of_id` 并迁移绑定；
   - `proposed_rekeys`：目标尚无同名资产，直接将 `source_key` 迁移为稳定 `repo:<id>` / `local_project:<id>`；
   - `unresolved`：原流水线未绑定仓库或本地项目，保持原样并给出明确原因。
2. **事务执行（`dry_run=false`）**：单事务落地并写审计日志，**全部历史 `TestResult` 行零删除、零丢失**。
