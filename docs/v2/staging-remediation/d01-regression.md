# D01 回归验证报告（LD-D01-01 ~ LD-D01-07）

- **绑定代码 SHA**：`fd32ba8726e5a70063adef80dfa3d41b3ecb8ddb`（D01 修复 commit：`c66c467`）
- **外部付费模型调用次数**：**0**（全部使用空模型配置、原文抽取兜底或仅测试环境允许的仓库既有 `test_double` 确定性替身）
- **新增回归测试文件**：`backend/tests/knowledge/test_worker_metadata_and_summary_e2e.py`

---

## 回归矩阵与实测结果

| ID | 场景 | 执行方式 | 实测结果 | 关键证据（请求计数 / Job / Summary / Usage） |
|---|---|---|---|---|
| **LD-D01-01** | 独立 fresh Worker 只加载实际启动入口 | 子进程 `python -c "register_all_handlers()"` + pytest `test_ld_d01_01_fresh_worker_cold_start_registers_all_metadata_without_api` | **PASS** | `METADATA_TABLE_COUNT=102`、`SORTED_TABLES_COUNT=102`、`has_model_configs=True`、`has_knowledge_summaries=True`、`api_imported=False`（未引入 `app.main`） |
| **LD-D01-02** | 有效 PostgreSQL 空 `model_configs`；真实 HTTP 提交；`allow_extractive_fallback=False` | 真实 HTTP `POST /summary-jobs` -> 独立子进程 Worker 执行（`test_ld_d01_02_empty_model_configs_fallback_off_in_fresh_worker`） | **PASS** | HTTP 201 入队；独立 Worker 退出码 0、无 `NoReferencedTableError`；`job.status="failed"`、`row.generation_status="failed"`、`row.is_current=False`（不再永久 `queued`）；`calls=0` |
| **LD-D01-03** | 同空 `model_configs` fixture；`allow_extractive_fallback=True` | 真实 HTTP `POST /summary-jobs` -> 独立子进程 Worker 执行（`test_ld_d01_03_empty_model_configs_fallback_on_in_fresh_worker`） | **PASS** | HTTP 201 入队；独立 Worker 退出码 0、无 `NoReferencedTableError`；HTTP 查询 `status="succeeded"`、`row.generation_status="ready"`、`row.is_current=True`；`calls=0`（0 未授权请求） |
| **LD-D01-04** | preview 无模型、未知/禁用/跨组织越权模型、SSRF 防护与生产禁 `test_double` | `test_ld_d01_04_negative_model_security_and_ssrf_guard` | **PASS** | preview 返回 200 `model_available=False`；未知模型与他组织模型返回 404 `SUMMARY_MODEL_NOT_FOUND`；禁用模型返回 400；loopback `127.0.0.1` 触发 `ssrf_blocked`；`ENVIRONMENT=production` 下 `test_double` 被拒绝 |
| **LD-D01-05** | 授权确定性 fixture；API -> 真实 Redis RQ -> 独立 `python -m app.workers.rq_worker --queues atp_background --burst` | `test_ld_d01_05_real_rq_worker_e2e_with_deterministic_test_double`（真 PostgreSQL + 真 Redis `127.0.0.1:6380/15` + 独立 RQ Worker 子进程） | **PASS** | 独立 RQ Worker 退出码 0、无 `NoReferencedTableError`；HTTP 查询 `status="succeeded"`、`row.generation_status="ready"`、`row.is_current=True`；HTTP `usage.calls == DB job.usage_json.calls >= 1`、`in_flight_calls=0` |
| **LD-D01-06** | 索引触发、周期补偿、重试、续跑与重复派发 | `tests/knowledge/test_budget_safety_closure.py`（F01-F07）+ `tests/knowledge/test_v2_budget_autosummary.py`（AC15-AC17）+ 全量 pytest | **PASS** | 12/12 既有预算安全与自动摘要用例全通过：崩溃预留恢复不双计、root 累计预算跨续跑/重试生效、60s 周期补偿与自动续跑失败可查询恢复均无回归 |
| **LD-D01-07** | 原始 RAG/reader、summary routing off/on、SuperAgent/三队列 smoke | `test_ld_d01_07_three_lane_queue_routing_smoke` + 全量 381 项 pytest | **PASS** | `atp_agent` / `atp_pipeline` / `atp_background` 三队列路由正确；原有知识库、RAG、SuperAgent 全部用例无回归 |

---

## 独立专项回归执行记录
- 命令：`pytest -v tests/knowledge/test_worker_metadata_and_summary_e2e.py tests/knowledge/test_budget_safety_closure.py tests/knowledge/test_v2_budget_autosummary.py`
- 结果：**18 passed, 0 failed in 40.62s**
- 同 SHA 全量门禁复测：`381 passed, 0 failed`（含全部 D01 回归用例）。

## Staging 验收边界提示
- 本地 LD-D01-05 使用仓库既有 `test_double` 确定性替身（仅在 `ENVIRONMENT=test` 允许，生产/Staging 环境默认强制拒绝）。
- 在 Staging 环境（`ENVIRONMENT=production`）上，D01-A/B/C（无模型 fallback off/on、preview、越权/未知模型与冷启动 metadata）可直接复测；涉及真实出站模型调用的 D01-D/E 与预算实网端到端若无批准的受控模型/fixture，仍需由服务器验收 Agent 依据现行验收策略标记或衔接。
