# 结构化产物生命周期、版本冲突与幂等入库契约

## 本轮整改

用例和脚本草稿使用模型条目和稳定 item_id。业务库写入按修订与选择项进行幂等处理，编辑使前一版角色复审过期。脚本内容字段统一为条目的 code。

## 1. 统一草稿产物模型（`superagent_artifacts` + `superagent_artifact_revisions`）

任何 Worker 产生的业务内容（用例、需求、测试点、接口定义/请求、业务场景、Web 步骤、自动化脚本、数据模板、Mock 规则、流水线、缺陷、报告、Markdown 分析）**一律先落库为结构化草稿产物，严禁未经人工审核静默覆写正式业务表**：
- 支持 14 种强类型 `artifact_type`（与前端 `ArtifactRegistry` 一一对应）；
- 每条产物维护 `current_revision`、`version`（乐观锁）、`review_status`（`pending | passed | needs_rework`）、`review_report_json`（Reviewer 检查意见）、`source_refs_json`（来源文档/Chunk/接口/运行 ID）与 `committed_refs_json`（已入库业务记录映射）。

## 2. 乐观锁、人机协同编辑与冲突保护

1. **人工编辑与 AI 建议严格隔离**：
   - 人工在共享编辑器保存修改时，必须携带 `expected_version`（乐观锁）；服务端以原子条件校验版本，匹配则写入 `author_type='human'` 新修订并递增 `version`，不匹配则返回 `409 ARTIFACT_VERSION_CONFLICT`（附最新修订内容与差异）。
   - 当人工正在编辑或已保存较新修订时，Worker 后续产生的修改或返修结果**只能以 `is_suggestion=True, base_revision=<old>` 作为独立建议修订存储，绝不覆盖人类最新修订**！
2. **选择性差异采纳与回滚**：
   - 后端提供 `GET /superagent/artifacts/{id}/diff?from_rev=X&to_rev=Y` 计算结构化条目级 Diff（如用例列表新增/修改/删除字段）及文本/代码行级统一 Diff；
   - 支持**逐项/逐字段/逐块选择性采纳或拒绝**，确认后的内容自动保留锁定，支持回滚至任意历史修订或基于最新人工修订重新生成建议（rebase/regenerate）。
3. **版本绑定审批（防陈旧批准覆盖新编辑）**：
   - 审核批准与正式入库请求强制携带 `approved_revision` 与目标业务记录的 `target_expected_versions`（当为更新既有资产，如旅程 2 改进已有用例时）；
   - 若期间人类在业务页或编辑器中修改了原用例导致目标版本号递增，服务端强制拒绝陈旧批准（`409 TARGET_RESOURCE_CONFLICT`），前端展示冲突差异并引导基于最新版本重新确认。

## 3. 经由归属业务服务的幂等入库

批准入库时，`ArtifactCommitService` **绝不绕过业务模块直插 SQL**，而是按 `artifact_type` 分发给对应真实业务 Service（并复核当前用户项目权限）：
- `test_case` → 复用 `TestManagementService`（创建或更新用例 + 写入 `TestCaseRevision`），支持**部分勾选条目入库**（`selected_item_ids`），未勾选条目绝不写入正式用例库；
- `test_point` / `requirement` → 复用 `RequirementService` / `PointService`；
- `api_definition` / `api_request` → 复用 `ApiTestingService`；
- `scenario_flow` → 复用 `ScenarioService`；
- `script` → 复用 `automation` 受控文件服务写入真实项目文件并记录 `ScriptFileRevision`；
- `mock_rule` / `data_template` / `pipeline` / `defect` / `report` / `web_step` → 分别委托对应业务 Service。
- **幂等保障**：每个条目绑定 `item_commit_key = f"artifact:{artifact_id}:rev:{rev}:item:{item_id}"` 持久化在 `committed_refs_json`，重放同一入库请求直接返回已创建的真实业务资源 ID，绝不产生重复记录；所有入库资源均记录关联 `task_id`、`artifact_id`、`artifact_revision`、`worker_run_id` 与 `trace_id` 供反向溯源。
