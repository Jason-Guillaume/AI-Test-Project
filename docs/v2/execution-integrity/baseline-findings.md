# 执行完整性与资产追溯基线审计报告（C0–C7 Baseline Findings）

> **审查基线**：`rebuild/v2 @ 7dcb9d461e3e662af0a7a4daf73d709fa8b714cd`  
> **工作区核查**：分支与基线 `0 ahead / 0 behind`；保留用户本地未跟踪文件（`.idea/`、`data/`、`docs/v2/superagent/SuperAgent-Implementation-Brief.docx`），未触碰任何运行中容器数据库。  
> **独立基线复跑状态**：前 9 项本地质量门禁全部通过（Ruff、Import Linter、前后端循环依赖、命名/行数/函数长度、语法/失效导入、禁止依赖与许可证台账、OpenAPI 契约一致性、前端 TS/ESLint/单测、Alembic 升降级与空库初始化）；基线收集 141 项后端 pytest（14/14 业务流程闭环核心基线测试通过），C0–C6 共新增 21 项专项验收测试，最终总后端测试数增至 162 项（全量结果详见 `test-results.md`）。

---

## 1. 源码级确认缺口清单（C0–C6）

### C0 · 证据策略与聚合裁决缺陷（P0）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/test_management/services/case_evidence_service.py:25-34,70-79` | `_latest_direct` 按 `TestResult.case_id` 只取最新 1 条结果，并在 `_derive_many` 中将所有直接运行结果无条件归入 `full` 桶，忽略 `link_id`、`coverage_role`（`partial` vs `full`）与必选绑定策略；仅 `automation_test` 检查 `coverage_role`。 | 仅绑定了 `partial` 的接口通过即可把业务用例误判为「已验证通过」；多绑定中一个通过会掩盖另一个失败或缺失。 |
| `backend/app/modules/test_management/asset_models.py:65-86` | `TestCaseExecutionLink` 缺少 `is_required`（必选 vs 独立替代）与 `version`（绑定版本），无法表达「全部必选绑定须通过 / 独立 full 替代可单独通过 / 矛盾证据须保留复核」。 | 后续修改绑定会追溯改变历史口径，且无法区分必选与可选替代策略。 |
| `backend/app/modules/test_management/services/case_run_executor.py:33-37` | 结果 `metrics_json` 缺少标准版本化证据信封（`coverage_role`、`is_required`、`binding_version`、`environment_id`、`provenance`、`manifest_digest`）。 | 无法还原执行当下生效的覆盖策略与上下文，历史无角色记录易被误提升为 `full`。 |

### C1 · 执行意图漂移与版本围栏缺失（P0）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/test_management/services/case_run_service.py:67-104` | `start()` 未校验 `preview` 生成的规范清单摘要（`preview_digest`），而是重新调用 `build_preview()`；幂等键仅按 `case-run:{project_id}:{key}` 匹配且未校验规范意图摘要与操作者作用域。 | 预览后到启动前修改用例/接口/场景/执行集/环境会静默跑新数据；同一幂等键复用不同载荷也会返回旧运行而非 `409`。 |
| `backend/app/modules/test_management/services/case_run_executor.py:40-95` | `_run_api()` 和 `_execute_group()` 在 Worker 运行期重新读取最新 `TestCase`、`ApiDefinition`、`BusinessScenario`，而非使用冻结的不可变执行清单。 | 排队期间修改断言、请求体或接口定义会导致实际执行与确认版本不一致。 |
| `backend/app/modules/test_management/services/case_selection.py:96-102` | `dedupe_key()` 对场景不区分用例测试数据/断言，且对非幂等（有副作用）接口在参数相同时仍共享执行；并行执行进度按 `index + 1` 而非单调计数器更新。 | 非幂等写接口可能被错误共享去重；不同场景测试数据被错误归并；并行进度回跳。 |

### C2 · 手工结果校验与并发完结竞态（P0）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/test_management/services/case_run_service.py:107-132` | `record_manual_result()` 直接复制请求体的 `status`，允许空步骤列表提交 `passed`，未校验步骤序号唯一性/越界/必选语义，且从实时 `TestCase.steps` 读步骤而非运行期不可变快照；缺少草稿与终态提交区分及乐观锁版本检查。 | 存在失败/阻塞/未执行步骤仍可提交总体 `passed`；重复/越界步骤索引未被拦截；修改用例后手工登记步骤错位。 |
| `backend/app/modules/test_management/services/case_run_service.py:135-145` & `case_run_executor.py:113-131` | `complete()` 与 `_finish_if_complete()` 均未对 `test_runs` 行加 `SELECT ... FOR UPDATE` 行锁，且 `reports` 表缺少针对 `case_run` 的唯一终态报告约束。 | 并发双点「完成运行」或手工完结与 Worker 完结并发时，可产生重复 `Report` 或绕过已完成锁写入结果。 |

### C3 · 专业执行器证据集成缺口（P1）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/web_testing/execution_service.py:218-236`、`backend/app/modules/security_testing/scan_executor.py:108-116`、`backend/app/modules/test_management/services/case_evidence_service.py:61-79` | Web UI、流水线与安全扫描结果未发出统一 C0 证据信封；`case_evidence_service.py` 仅消费直接运行与 `automation_test`，未统一消费 `web_case`/`pipeline`/`security_scan` 适配结果并按真实证据范围约束（如安全扫描 0 发现或流水线 exit 0 不得直接作为业务用例全量通过）。 | 专业执行器证据无法以可解释口径汇聚至用例历史；前端执行绑定缺少能力标签与直达专业页+返回上下文导航。 |

### C4 · Allure / JUnit 双流采集丢失与重复计数风险（P1）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/automation/step_executor.py:210-227` | 当 `spec.junit_xml_paths` 与 `spec.allure_results_dir` 同时配置时，仅解析 JUnit 而跳过 `parse_allure_results_dir()`，导致 Allure 中的 `case_key`、`historyId`、参数与排除规则全部丢失。 | 同时产出 JUnit + Allure 的真实 pytest 流水线丢失业务用例映射；若简单同时追加则会造成双倍计数。 |
| `backend/app/modules/automation/result_archiver.py:366-396` | `_persist_test_results` 与报告发布在同一事务中未隔离资产同步异常，同步失败可能阻断 Allure 报告发布与飞书通知。 | 报告主链路可靠性受资产入库异常连带影响。 |

### C5 · 代码自动化身份分裂与入库冲突缺口（P1）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/automation/result_archiver.py:94` | 流水线资产同步硬编码 `source_key=f"pipeline:{pipeline_id or 0}"`，未按仓库 ID（`repository_id`）或本地项目（`local_project_id`）归一。 | 同一代码仓库的冒烟流水线与全量流水线创建两套重复 `automation_tests` 资产。 |
| `backend/app/modules/test_management/asset_models.py:92-122` & `automation_ingest_service.py:125-150` | `AutomationIngestion` 唯一约束包含 `input_checksum`，导致同一 `source_key + run_identity` 变更载荷时被静默当成新导入接收；并发导入未捕获唯一键冲突重试；`AutomationTest` 唯一键缺少 `framework`；`_map_case_keys` 自动建链默认 `coverage_role="full"` 且未检测 `external_id` 重复或 `TC-{id}` 歧义。 | 同一次运行改包后产生重复结果；并发导入可能 500；未审核标签链接直接产生虚假 `full` 通过。 |

### C6 · 当前版本覆盖率与生命周期门禁缺口（P1）

| 源码锚点 | 确认问题 | 风险影响 |
| --- | --- | --- |
| `backend/app/modules/test_management/services/requirement_coverage_service.py:22-148` | 旧需求覆盖率服务独立查询 `TestResult`，不走 `case_evidence_service` 统一策略；将已关联用例数标为覆盖率，分母为 0 时输出 `0.0`/`100.0` 而非 `None (N/A)`，未过滤归档用例与环境。 | 需求页与执行覆盖口径分裂，空需求或仅部分证据被误计为已验证。 |
| `backend/app/modules/test_management/services/case_evidence_service.py:25-79` | 未校验证据对应的 `case_version` 是否匹配当前 `TestCase.version`，也未将过时版本证据标为「需重新验证」。 | V1 通过后修改断言至 V2，V2 仍显示通过；测试环境通过结果在未筛选环境时易与预发混淆。 |
| `backend/app/modules/test_management/services/case_selection.py:59-93` & `case_run_service.py:148-160` | `expand_execution_set()` 未拦截已归档执行集；`load_selected_cases()` 未排除 `archived_at IS NOT NULL` 的显式选中用例；`rerun_failed()` 直接用当前版本重跑而不区分原不可变清单与当前版本。 | 已归档执行集/用例可被选中运行；失败重跑无版本溯源语义。 |

---

## 2. 环境与依赖基线核查

- **数据库**：本地独立测试库 `postgresql+psycopg://atp_v2:***@127.0.0.1:5433/testplatform_v2_test`（`atp-v2-postgres` 容器健康）。
- **Alembic Head**：`add_business_workflow_closure`（单一 head）。
- **Allure CLI**：`/Users/a1/.local/opt/allure/node_modules/.bin/allure` 可用。
- **Playwright**：`backend/.venv` 已安装 Python `playwright`，本地缓存含 Chromium 1234/1243/1248/1255；Firefox/WebKit 浏览器二进制当前未安装（将在 C7 阶段核实或按实记录状态）。
- **跨切面基线检查**：`fd140be` 已移除模型定价与 Token 配额强制；本次不恢复定价或配额逻辑，保持既有超时、并发上限、迭代上限、取消、重试限制与 RAG 知识作用域拒绝行为完整有效。
