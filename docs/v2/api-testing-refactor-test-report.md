# 接口测试、Mock 与测试数据工厂重构验收测试报告

- **分支与 Worktree**：`refactor/api-testing`（基于 `rebuild/v2` `229d859`）
- **测试数据库**：独立 PostgreSQL 16 `testplatform_v2_api_test`（`alembic upgrade head` 从空库初始化）
- **验证时间**：2026-12-01

---

## 一、实际测试命令与结果

### 1. 开源组件 PoC 验证（12/12 通过）
```bash
cd backend && .venv/bin/python scripts/poc_api_mock_datafactory_oss.py
```
- **结果**：退出码 `0`，12 个候选组件全部通过，详见 [poc-api-mock-datafactory-oss-log.md](poc-api-mock-datafactory-oss-log.md)。

### 2. 全量后端回归 + 本领域专项验收（18/18 通过）
```bash
cd backend && TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_api_test" .venv/bin/python -m pytest tests/ -v
```
- **结果**：`18 passed in 33.11s`（0 failed, 0 skipped）
  - 原有全平台回归测试（`test_01`–`test_05`）：**14/14 PASSED**（含 53 张物理表与 ORM 一致性校验、无 LangGraph 硬校验、P2-P3 全部 9 项业务闭环、P4-P5 Agent 与 AI 评测、RBAC 与租户隔离）。
  - 本次重构专项测试（[test_api_mock_datafactory_refactor.py](../../backend/tests/test_api_mock_datafactory_refactor.py)）：**4/4 PASSED**
    1. `test_api_asset_management_imports_and_unified_http_kernel` — 接口集合/详情/标签/版本历史/关联用例、Postman/Bruno `.bru`/cURL 批量导入与差异预览、加密凭据安全注入与快照脱敏、JSON/Form/Multipart 文件上传、断言成功/失败、JSONPath/Header 提取、GET 幂等重试 vs POST 严禁重试、SSRF 拦截、RESPX 单元测试替身。
    2. `test_schemathesis_hypothesis_contract_testing` — 真实 Schemathesis 4.34.4 + Hypothesis 6.170.27 正向/负向/边界生成、违反响应 Schema 失败捕获、可复现 `seed` 与 `reproduce_curl`、写入统一 `TestRun(run_type="contract")` 与 `Report(report_type="contract")`。
    3. `test_mocking_engine_matching_scenarios_faults_and_isolation` — 路径参数/Header/Query/Body 匹配、动态 Faker/Request 模板响应、响应延迟、异常故障注入（`malformed_json`）、场景状态机流转与重置、日志过滤清空、跨项目隔离。
    4. `test_data_factory_seeded_chinese_io_provisioning_and_isolation` — 中文业务数据（校验码合法身份证/银行卡/统一社会信用代码/车牌）、可复现随机种子、Hypothesis 边界模式、异常模式、Polyfactory 强类型批量造数、JSON/CSV/Excel 导入导出、`${dataset.*}` 参数引用、前置授权接口造数与后置自动清理、生产环境 403 保护与跨项目 404 隔离。

### 3. 安全静态扫描
```bash
grep -rn "eval(\|exec(\|langgraph" backend/app/modules/api_testing/ backend/app/modules/mocking/ backend/app/modules/data_factory/
```
- **结果**：`0` 命中（`SECURITY_GREP_CLEAN`）。

---

## 二、代码职责拆分与净变更统计

- **`api_testing`**（原 617 行单体 `service.py` 按职责拆分为 6 个清晰模块）：
  - `http_executor.py`（378 行）：全平台唯一可复用 HTTP 执行内核（连接池、SSRF、授权目标、Multipart 上传、安全重试、错误归一化）
  - `contract_runner.py`（345 行）：真实 Schemathesis + Hypothesis 契约测试执行器
  - `parsers.py`（535 行）：cURL / OpenAPI / Swagger / Postman / Bruno `.bru` 导入导出解析器
  - `template_renderer.py`（165 行）：模板替换、路径参数解析、凭据加密注入与脱敏
  - `assertions.py`（128 行）：状态码 / JSONPath / JSON Schema / Header / 耗时断言与变量提取
  - `service.py` / `router.py` / `schemas.py`：薄编排服务、REST 路由与 Pydantic v2 契约
- **`mocking`**（唯一正式运行期 Mock 规则体系）：
  - `rule_matcher.py`（165 行）、`wiremock_adapter.py`（84 行）、`schemas.py`（97 行）、`service.py`（339 行）、`router.py`（136 行）
- **`data_factory`**（**净减约 3,200 行**）：
  - 删除 `tools/` 下 7 个 GeniusQA 冗余文件（共 **-4,007 行**，含 952 行 `random_tools.py`）
  - 替换为 `generators.py`（263 行）、`io_codecs.py`（88 行）、`encoding_crypto.py`（60 行）、`schemas.py`（83 行）、`service.py`（426 行）、`router.py`（186 行）

---

## 三、未验证项与已知风险

1. **外部 WireMock 容器联调**：本机未启动独立 WireMock JVM 容器，已通过单元测试与协议 PoC 验证 `wiremock_adapter.py` 映射构造及降级 no-op 行为；若生产启用外部 WireMock，需在部署环境配置 `WIREMOCK_ADMIN_URL` 后做容器联调。
2. **多 Worker 场景状态持久化**：当前 Mock 场景状态 `_SCENARIO_STATES` 保存在进程内存（按 `(project_id, scenario_name)` 隔离）；若后续扩容为多 uvicorn worker，建议迁移至 Redis 哈希表。
3. **专用物理列迁移**：当前保持 100% 兼容 `0001`–`0003` 表结构，待公共基线合并 `docs/v2/api-testing-oss-and-migration-proposal.md` §三 迁移提案后，可将 `tags` / `match_body` / `fault_config` / `seed` 切换至独立物理列。
