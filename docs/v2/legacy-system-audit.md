# 旧系统基准分析与保留需求清单（Legacy System Audit）

> 本文档记录 AI-Test-Project V1（旧系统）在重构起点的真实量化事实，以及 V2 必须继承的业务需求、安全规则与回归验收基线。旧系统代码不再作为 V2 架构基础，仅作业务规则和回归验证参考。

## 1. 基准提交与环境信息

| 项目 | 实测值 |
| --- | --- |
| 仓库地址 | `https://github.com/Jason-Guillaume/AI-Test-Project.git` |
| 旧系统分析基准分支 | `origin/main` |
| 旧系统基准提交 SHA | `f1cc22d3cc8191d736f6953553c258ca3fa989bc`（`f1cc22d`） |
| 基准提交说明 | `merge: 将 Jenkins MCP SSE 解析与纯 HTTP Git 分支查询修复合入 main` |
| V2 独立重构分支 | `rebuild/v2`（基于 `origin/main` `f1cc22d` 创建并推送至 `origin/rebuild/v2`） |
| 本机验证环境 | Python 3.14.5、Node.js（`/Users/a1/.local/opt/node/bin/node`）、Docker（运行 `pgvector/pgvector:pg16`、`redis:7-alpine`） |
| 数据库隔离原则 | 旧库 `testplatform_dev` 严禁修改、清空或覆盖；V2 使用独立 PostgreSQL 数据库（如 `testplatform_v2` / `testplatform_v2_test`） |

---

## 2. 旧系统代码与数据库量化盘点

### 2.1 总体规模

| 维度 | 旧系统实测值 | 核验命令 / 依据 |
| --- | --- | --- |
| 后端 Python 文件数 | **792** | `find backend/app -name '*.py' \| wc -l` |
| 后端代码总行数 | **115,811** | `find backend/app -name '*.py' -exec cat {} + \| wc -l` |
| 前端 TS/TSX 文件数 | **294** | `find frontend/src \( -name '*.ts' -o -name '*.tsx' \) \| wc -l` |
| 前端代码总行数 | **61,244** | `find frontend/src \( -name '*.ts' -o -name '*.tsx' \) -exec cat {} + \| wc -l` |
| ORM `__tablename__` 定义数 | **302** | `grep -rn '__tablename__' backend/app \| wc -l` |
| 实际 PostgreSQL 表数量（`testplatform_dev`） | **210** | `SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema');` |
| Alembic 历史迁移脚本数 | **114** | `ls -1 backend/alembic/versions/*.py \| wc -l` |
| 后端 pytest 测试文件数 | **111** | `ls -1 backend/tests/*.py \| wc -l` |
| 前端控制台页面模块数 | **21** | `ls -1 frontend/src/pages/console` |
| 前端管理端页面模块数 | **12** | `ls -1 frontend/src/pages/admin` |

### 2.2 后端目录与表膨胀分布

`backend/app/` 顶层同时并存 12 个横向/纵向目录，存在明显的职责重叠与多套状态/编排并存：

| 目录 | 文件数 | 代码行数 | ORM 表定义数 | 暴露的核心结构问题 |
| --- | ---: | ---: | ---: | --- |
| `features/` | 493 | 74,774 | 216 | 12 个业务模块内部各自建表与封装，边界重叠 |
| `orchestration/` | 49 | 9,788 | 18 | 与 `execution/`、`agents/`、`automation_center/` 形成多套编排 |
| `platform/` | 57 | 9,086 | 16 | 与 `core/` 职责混杂 |
| `agents/` | 66 | 7,211 | 14 | 强绑定 `langgraph`（`StateGraph`），存在 `workflows/legacy/` 与 `runtime/subagents.py` 双轨 |
| `core/` | 32 | 2,901 | 17 | 基础层耦合过多业务表 |
| `tools/` | 42 | 2,849 | 2 | 工具定义分散在 `tools/`、`skills/`、`mcp/` 三处 |
| `lifecycle/` | 5 | 2,702 | 3 | 单模块承担跨模块归档/删除补丁逻辑 |
| `knowledge/` | 13 | 2,341 | 10 | 独立 RAG 检索与文档表，与业务上下文割裂 |
| `execution/` | 13 | 1,806 | 0 | 独立执行抽象层，与 `orchestration/`、`test_management/` 重叠 |
| `llm/` | 5 | 955 | 0 | 自研 OpenAI 兼容 httpx 封装 |
| `mcp/` | 7 | 702 | 2 | 自研 MCP 管理，含历史 SSE 解析补丁 |
| `skills/` | 8 | 395 | 4 | 独立 Skill 表，与工具体系割裂 |

`features/` 内部细分：

| Feature | 文件数 | 代码行数 | ORM 表定义数 |
| --- | ---: | ---: | ---: |
| `security_testing` | 110 | 18,389 | 25 |
| `test_management` | 73 | 10,411 | 45 |
| `test_data` | 67 | 8,962 | 23 |
| `defects` | 26 | 7,244 | 20 |
| `api_catalog` | 52 | 5,974 | 18 |
| `automation_center` | 20 | 5,850 | 11 |
| `business` | 58 | 5,185 | 23 |
| `asr_evaluation` | 29 | 5,101 | 36 |
| `mocking` | 24 | 4,361 | 8 |
| `web_testing` | 19 | 1,355 | 5 |
| `reports` | 9 | 1,187 | 2 |
| `dashboard` | 5 | 748 | 0 |

### 2.3 LangGraph 强耦合位置（V2 必须彻底清除）

旧系统在 `backend/requirements.txt` 引入 `langgraph>=1.2,<2`，且在以下位置直接依赖 `langgraph.graph.StateGraph`：
- `backend/app/agents/workflows/legacy/graph.py`
- `backend/app/agents/workflows/legacy/state.py`
- `backend/app/agents/runtime/subagents.py`
- `backend/app/agents/services/case_generation_service.py`

---

## 3. 必须保留的旧系统业务需求与验收规则

V2 全量替换旧代码实现，但必须保留以下经过验证的核心业务规则与安全要求：

1. **多组织与项目隔离**：组织（`Organization`）→ 项目（`Project`）→ 成员角色（平台管理员 / 组织角色 / 项目 `owner`、`member`/`tester`、`viewer`）；跨组织与跨项目越权统一隐藏资源存在性（404）或严格鉴权拒绝（403，接口策略统一）。
2. **安全基线**：
   - 所有鉴权与权限检查在后端执行；
   - JWT + 密码 bcrypt 哈希 + 凭据 Fernet 加密存储（严禁明文出现在响应、日志与 LLM 上下文）；
   - 登录/注册限流与账户锁定；
   - 出站 HTTP 请求必须走 DNS 校验 + IP Pinning（防 SSRF / DNS Rebinding）并校验项目授权目标范围；
   - 生产环境名禁止写库/破坏性操作与未经授权的主动安全扫描；
   - 高风险 Agent 工具与 Web 自动化操作必须经过策略校验及人工确认。
3. **测试资产与执行闭环**：
   - 测试套件（层级目录）、测试用例（含步骤、前置条件、预期结果、外部 ID、Excel/CSV 导入导出）、测试计划、测试执行、测试结果（含 CI JUnit XML 导入）、测试报告与公开只读报告分享；
   - 缺陷管理全生命周期（状态流转、关联用例与执行、批量操作、导入导出、通知/Webhook）。
4. **接口管理与自动化**：
   - 接口集合与接口定义（OpenAPI/Swagger YAML/JSON 导入）、环境与变量、请求调试与断言、接口自动化执行与统一结果落库。
5. **扩展测试能力（分阶段落地）**：
   - P3：API 自动化、Playwright Web UI 自动化、WireMock、数据工厂（Faker + 独立工具函数）、CI/流水线集成（Dagu/Jenkins/云效/Allure）、授权范围内 OWASP ZAP 安全测试；
   - P4：无 LangGraph 的 Pydantic AI Agent Runtime、工具治理、MCP 接入、知识库检索与 Agent 工作台；
   - P5：LLM/Agent/RAG/ASR（JiWER）/说话人分离（pyannote.metrics）/AI 安全（Promptfoo）统一评测体系。
6. **保留资产清单**：
   - Git 完整提交历史与 `main` / `develop` 远程分支；
   - `docs/` 下历史问题复盘与方案记录（P1 时整理归档至 `docs/legacy/`，不丢弃）；
   - 旧数据库备份脚本与必要的数据迁移映射脚本；
   - `backend/tests/` 中的业务验收场景与回归边界条件（作为 V2 重写 pytest 回归用例的规格参考）。
