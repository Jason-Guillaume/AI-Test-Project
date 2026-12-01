# 接口测试、Mock 与测试数据工厂重构：开源评估、依赖变更、迁移提案与契约说明

> 独立分支：`refactor/api-testing`（基于 `rebuild/v2` `229d859` 创建独立 Worktree）
> 覆盖领域：`backend/app/modules/api_testing/`、`backend/app/modules/mocking/`、`backend/app/modules/data_factory/`

---

## 一、12 个候选开源项目审查与选型矩阵

所有候选项目均已通过真实 PoC 脚本 [poc_api_mock_datafactory_oss.py](../../backend/scripts/poc_api_mock_datafactory_oss.py) 在 Python 3.14.5 + PostgreSQL 16 环境下实测验证，完整日志见 [poc-api-mock-datafactory-oss-log.md](poc-api-mock-datafactory-oss-log.md)。

| 候选项目 | 许可证 | 固定版本 / 审查来源 | 源码 / 包位置 | 采用方式 | 兼容性（Python 3.14 / FastAPI / SA2） | PoC 验证结论 |
| --- | --- | --- | --- | --- | --- | --- |
| **HTTPX** | BSD-3-Clause | `0.29.0` | `encode/httpx` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测连接池复用、超时、`trust_env=False` 与 `GuardedTransport` 防 SSRF 通过 |
| **Schemathesis** | MIT | `4.34.4` | `schemathesis/schemathesis` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测 `from_dict` + `GenerationMode.POSITIVE/NEGATIVE` + `Response.from_httpx` + `as_curl_command` 通过 |
| **Hypothesis** | MPL-2.0 | `6.170.27` | `HypothesisWorks/hypothesis` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测 `@seed` 确定性复现、边界策略生成及 Schemathesis 契约驱动通过 |
| **jsonschema** | MIT | `4.26.0` | `python-jsonschema/jsonschema` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测响应体 JSON Schema 契约断言（正/负向）通过 |
| **jsonpath-ng** | Apache-2.0 | `1.17.0` | `h2non/jsonpath-ng` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测 JSONPath 变量提取与字段断言通过 |
| **Bruno** | MIT | `80313f8f`（设计参考） | `usebruno/bruno` | `CUSTOM_REQUIRED`（仅解析器，不引 Node 运行时） | 不引入 Node.js / 第二执行器 | 实测自研纯 Python `.bru` DSL 与 Bruno JSON 集合解析器通过 |
| **Faker** | MIT | `40.63.0` | `joke2k/faker` | `SDK_INTEGRATION`（主选） | 完全兼容 | 实测 `Faker("zh_CN")` 中文业务数据与 `seed_instance` 可复现种子通过 |
| **Polyfactory** | MIT | `3.5.0` | `litestar-org/polyfactory` | `SDK_INTEGRATION`（主选） | 完全兼容 Pydantic 2.14 | 实测 Pydantic v2 动态模型强类型造数与 `seed_random` 复现通过 |
| **factory_boy** | MIT | `3.3.3` | `FactoryBoy/factory_boy` | **不作为主选**（已评估） | 兼容，但偏 Django/ORM 静态类定义 | 与 Pydantic v2 动态 Schema 场景契合度不如 Polyfactory + Faker，不引入生产依赖 |
| **WireMock** | Apache-2.0 | Docker 官方镜像 / Admin API v3 | `wiremock/wiremock` | `SERVICE_INTEGRATION`（可选外部适配器） | JVM 进程需独立容器，不适合强依赖 | 保留 `wiremock_adapter.py` 可选同步；运行期由平台内置单一规则引擎提供零额外 JVM 的项目隔离 Mock 服务 |
| **RESPX** | BSD-3-Clause | `0.23.1` | `lundberg/respx` | `SDK_INTEGRATION`（**仅限测试依赖**） | 完全兼容 HTTPX 0.29 | 实测作为 Python HTTPX 单元测试替身通过；**严禁**冒充独立运行期 Mock 服务 |
| **GeniusQA** | MIT | `4e036857` | `GeniusQA/GeniusQA` | **已淘汰替换** | 历史 7 文件 4,007 行冗余（含 952 行 `random_tools.py`） | 已彻底删除 `data_factory/tools/` 全部 7 个冗余文件，由 Faker + Hypothesis + Polyfactory + 标准库替代 |

---

## 二、依赖变更清单（`backend/requirements.txt`）

严格遵循最小依赖原则，未引入 `LangGraph`、未引入 `factory_boy` 到生产依赖、未引入外部 CI 或 AI 评测依赖：

- **显式声明生产依赖**：
  - `hypothesis>=6.100.0,<7.0`（此前仅作为 schemathesis 传递依赖，现显式声明供契约测试与边界数据生成使用）
  - `polyfactory>=3.0.0,<4.0`（供测试数据工厂 Pydantic v2 动态模型强类型批量造数使用）
- **新增测试依赖**：
  - `respx>=0.22.0,<1.0`（仅用于 Python HTTPX 单元测试替身，绝不用于运行期 Mock 服务）
- **代码净减量**：
  - 删除 `backend/app/modules/data_factory/tools/`（7 个文件，共删除 **4,007 行**，含 952 行 `random_tools.py`）。

---

## 三、数据库迁移提案（Migration Proposal）

为严格遵守多 Agent 并行工作树边界（不修改共享 `alembic/versions/` 与公共 `test_05` 的 53 张表基线校验），本轮重构在保持 **100% 向后兼容 `0001`–`0003` 物理表结构**的前提下，已通过现有 JSONB 列与 `audit_logs` 完成全部业务持久化。

待公共基线负责人统一合并下一次 Alembic 迁移（建议编号 `0004_api_mock_datafactory_extensions`）时，建议新增以下专用列（零破坏、可回滚）：

```sql
-- 1. api_definitions 增加显式标签列（替代当前 auth_config._tags 托管）
ALTER TABLE api_definitions ADD COLUMN tags JSONB NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX ix_api_definitions_tags_gin ON api_definitions USING gin (tags);

-- 2. mock_rules 增加显式请求体匹配与故障注入列（替代当前 match_headers._match_body/_fault_config 托管）
ALTER TABLE mock_rules ADD COLUMN match_body JSONB NULL;
ALTER TABLE mock_rules ADD COLUMN fault_config JSONB NULL;

-- 3. data_pools 增加可复现种子与生成模式列
ALTER TABLE data_pools ADD COLUMN seed BIGINT NULL;
ALTER TABLE data_pools ADD COLUMN generation_mode VARCHAR(24) NOT NULL DEFAULT 'normal';
```

---

## 四、面向前端与业务场景负责人的稳定契约

### 4.1 后端内部 Python 服务契约（供业务场景 / 测试管理 / 安全测试 / Agent 复用）

- **唯一 HTTP 执行内核**：`app.modules.api_testing.http_executor.HttpExecutionKernel.execute(db, HttpExecutionRequest(...)) -> HttpExecutionResult`
  - 同时保留向后兼容封装 `app.modules.api_testing.service.send_controlled_http_request(...)`。
- **统一断言与变量提取**：
  - `app.modules.api_testing.assertions.evaluate_assertions(...)`
  - `app.modules.api_testing.assertions.extract_variables(...)`
- **模板渲染与凭据注入**：`app.modules.api_testing.template_renderer.render_template(...)`
- **数据集参数引用解析**：`app.modules.data_factory.service.DataFactoryService.resolve_dataset_references(db, auth, project_id, payload)`（支持 `${dataset.<pool_id>.<index>.<field>}`）。

### 4.2 REST API 契约清单（统一挂载 `/api/v1`）

- **接口管理（`api_testing`）**：
  - 集合：`GET|POST /projects/{project_id}/api-collections`、`PATCH|DELETE /projects/{project_id}/api-collections/{collection_id}`
  - 接口：`GET|POST /projects/{project_id}/apis`（支持 `collection_id` / `keyword` / `tag`）、`GET|PATCH|DELETE /projects/{project_id}/apis/{api_id}`
  - 变更历史与用例关联：`GET /projects/{project_id}/apis/{api_id}/history`、`GET /projects/{project_id}/apis/{api_id}/test-cases`
  - 导入导出：`POST /projects/{project_id}/apis/import/preview`、`POST /projects/{project_id}/apis/import`（支持 `openapi`/`curl`/`postman`/`bruno` 与 `conflict_strategy`）、`GET /projects/{project_id}/apis/{api_id}/export-curl`
  - 在线调试与历史：`POST /projects/{project_id}/apis/{api_id}/debug`（支持 JSON/Form/Multipart 文件上传/断言/提取/重试）、`GET /projects/{project_id}/api-debug-histories`
  - 契约测试：`POST /projects/{project_id}/apis/contract-test`（Schemathesis + Hypothesis，结果写入统一 `TestRun(run_type="contract")` 与 `Report(report_type="contract")`）
- **Mock 管理（`mocking`）**：
  - 规则：`GET|POST /projects/{project_id}/mock-rules`、`PATCH|DELETE /projects/{project_id}/mock-rules/{rule_id}`、`PATCH /projects/{project_id}/mock-rules/{rule_id}/toggle`
  - 场景状态：`GET /projects/{project_id}/mock-scenarios`、`POST /projects/{project_id}/mock-scenarios/reset`
  - 日志：`GET|DELETE /projects/{project_id}/mock-logs`
  - 运行期入口：`ANY /mock/{project_id}/{subpath:path}`
- **测试数据工厂（`data_factory`）**：
  - 工具调用：`POST /projects/{project_id}/data-factory/invoke`
  - 模板：`GET|POST /projects/{project_id}/data-templates`、`PATCH|DELETE /projects/{project_id}/data-templates/{template_id}`
  - 数据集与造数：`GET /projects/{project_id}/data-pools`、`POST /projects/{project_id}/data-pools/generate`（支持 `seed`/`mode`/`provision_via_api`）、`POST /projects/{project_id}/data-pools/import`、`GET /projects/{project_id}/data-pools/{pool_id}/export?format=json|csv|excel`、`POST /projects/{project_id}/data-pools/{pool_id}/cleanup`
  - 参数引用与历史：`POST /projects/{project_id}/data-factory/resolve-references`、`GET /projects/{project_id}/data-factory/history`
