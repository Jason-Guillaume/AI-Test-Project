# 08 - P0-P1 阶段交付报告（开源审计与平台基础工程全量重建）

> 分支：`rebuild/v2`（基于 `origin/main` 基准提交 `f1cc22d3cc8191d736f6953553c258ca3fa989bc`）

## 1. 已完成功能

### P0 阶段（审计、调研、PoC 与冻结）
- 完成旧项目（`f1cc22d`）9 维度全量审计与 7 类处置矩阵，特别登记 11 项特色业务规则（[00-legacy-audit.md](00-legacy-audit.md)）。
- 在隔离临时目录浅克隆并实审 10+ 候选开源项目源码、LICENSE 与技术指标（[01-open-source-research.md](01-open-source-research.md)）。
- 完成 7 项 PoC 实测与选型淘汰论证（[07-poc-results.md](07-poc-results.md)）。
- 产出全套 9 份规范文档及 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)、[docs/source-migration-matrix.md](../source-migration-matrix.md)。

### P1 阶段（归档替换与全新基础工程）
- **安全归档与代码替换**：将旧 `docs/` 归档至 `docs/legacy/`；在 `rebuild/v2` 分支移除不再使用的旧 `backend/app`、`backend/alembic`、`backend/tests`、`frontend/src`、`frontend/e2e`（原历史与旧数据库 `testplatform_dev` 完好无损）。
- **全新后端基础工程（FastAPI + SQLAlchemy 2.x + PostgreSQL + Alembic）**：
  - 配置管理与生产弱密钥拦截、连接池与事务、全新 Alembic baseline `0001_v2_baseline`（11 张核心业务表）、统一分页与异常信封 `{code, message, request_id}`、结构化日志与 `X-Request-ID`；
  - 认证与安全：注册、登录、连续 5 次错密账号锁定（423）、退出登录 `revoked_tokens` 立即吊销、改密递增 `token_version` 全端失效、Token 过期校验、API Token 创建与吊销、Fernet 凭据加密与脱敏、DNS Pinning SSRF 防护（`outbound_http.py`）；
  - 业务管理：用户管理（平台管理员）、组织管理与成员 RBAC、项目管理（归档/恢复）与成员 RBAC、环境管理（默认环境保护与 `is_production` 标记）、加密凭据管理、授权出站目标白名单、操作审计与工作台概览；
  - 健康检查：`/healthz` 与 `/readyz`；OpenAPI Schema 导出脚本 `backend/scripts/export_openapi.py`。
- **全新前端基础工程（React 18 + TS strict + Vite + Ant Design 5 + ProComponents）**：
  - OpenAPI 强类型生成流水线（`npm run gen:api` → `frontend/src/api/schema.d.ts`）+ 统一 Axios 客户端与错误解包；
  - 统一基础组件：`AppLayout`（`ProLayout`）、`PageShell`（`PageContainer`）、`StatusView`（加载/空态/错误重试）、`ProTable`、`ModalForm`、`ProDescriptions`；
  - 6 个真实可用页面（登录/注册、工作台、组织管理、项目管理及配置抽屉、操作审计、平台管理员用户管理），**零空页面、零虚假菜单**。
- **独立容器编排**：新增 [docker-compose.v2.yml](../../docker-compose.v2.yml)（独立容器与独立数据库卷 `atp_v2_pgdata`，不与旧系统冲突）。

---

## 2. 源码来源
- `jamofer/testjam`（`c23f6767`, MIT）：认证锁定、Fernet 凭据加密、DNS Pinning SSRF 防护传输层（`outbound_http.py`）、项目/环境/权限模型。
- `fastapi/full-stack-fastapi-template`（`f8c6c147`, MIT）：配置安全校验、Docker Compose 与 pytest 组织规范。
- `ant-design/pro-components`（MIT）+ `openapi-typescript`（MIT）：前端统一中后台组件与 OpenAPI 类型生成。
- 最小化自研（`CUSTOM_REQUIRED`）：`Organization` 一级多租户隔离、JWT 服务端吊销黑名单与 `token_version`、统一异常信封、操作审计与工作台概览。

---

## 3. 实际修改文件摘要
- 归档：`docs/*` → `docs/legacy/*`
- 新增/重建后端：`backend/requirements.txt`、`backend/Dockerfile`、`backend/alembic.ini`、`backend/alembic/{env.py,script.py.mako,versions/0001_v2_baseline.py}`、`backend/scripts/{seed_admin.py,export_openapi.py}`、`backend/app/{main.py,core/*,modules/system/*,modules/projects/*}`、`backend/tests/{conftest.py,test_01_foundation_and_auth.py,test_02_rbac_and_isolation.py}`
- 新增/重建前端：`frontend/package.json`、`frontend/Dockerfile`、`frontend/openapi.json`、`frontend/src/{main.tsx,App.tsx,index.css,vite-env.d.ts,api/*,auth/*,components/*,layouts/*,pages/*}`、`frontend/e2e/p1-smoke.spec.ts`
- 新增编排与文档：`docker-compose.v2.yml`、`docs/v2/00-legacy-audit.md` ~ `docs/v2/08-phase-p0-p1-delivery.md`

---

## 4. 新增及删除依赖
- **后端删除**：彻底删除 `langgraph` 及旧版 `playwright`、`langfuse`、`pypdf`、`pgvector`、`Faker`、`openpyxl`、`PyYAML`（后几项将于对应 P2–P5 阶段按需引入，保持 P1 极简无冗余）。
- **后端保留/确立**：`fastapi`、`uvicorn[standard]`、`sqlalchemy>=2.0.36`、`alembic`、`psycopg[binary]`、`pydantic[email]`、`pydantic-settings`、`PyJWT`、`bcrypt`、`cryptography`、`httpx`、`redis`、`python-multipart`、`pytest`、`pytest-asyncio`。
- **前端新增**：`@ant-design/pro-components`（dependencies）、`openapi-typescript`（devDependencies）。

---

## 5. 数据库变化
- 旧库 `testplatform_dev`（210 张表）：**零修改，完全隔离**。
- 新库 `testplatform_v2` / `testplatform_v2_test`：从空库执行全新 `0001_v2_baseline` 迁移，PostgreSQL `information_schema.tables` 实测共有 **11 张自有业务表**（`users`, `revoked_tokens`, `organizations`, `organization_members`, `api_tokens`, `audit_logs`, `projects`, `project_members`, `environments`, `credentials`, `authorized_targets`）。

---

## 6. 实际测试命令与结果（11 项硬验收全部通过）

| 验收项 | 实际执行命令 | 实测结果 |
| --- | --- | --- |
| 空库 Alembic 迁移 | `alembic upgrade head && alembic current` | **通过**（`0001_v2_baseline (head)`，11 张表） |
| 管理员幂等初始化 | `python scripts/seed_admin.py`（执行 2 次） | **通过**（首次创建，二次幂等跳过） |
| 后端全量 pytest（含登录/退出/Token 过期与吊销/锁定/RBAC/跨组织与跨项目越权 404/凭据加密/SSRF） | `pytest tests/ -v` | **通过（6 passed in 6.45s）** |
| 前端 OpenAPI 类型生成 | `cd frontend && npm run gen:api` | **通过**（104.7ms 生成 `src/api/schema.d.ts`） |
| 前端类型检查与生产构建 | `cd frontend && npm run typecheck && npm run build` | **通过**（0 TS 错误，built in 891ms） |
| Docker Compose 独立启动 | `docker compose -f docker-compose.v2.yml up -d --build` | **通过**（4 个容器全部 Healthy/Started） |
| 健康探针实测 | `curl -sf http://127.0.0.1:8010/healthz` & `/readyz` & `http://127.0.0.1:5180/` | **通过**（`ok` / `ready` / `200 OK`） |
| 基础浏览器 E2E（登录→建组织→建项目→看审计→退出） | `E2E_BASE_URL=http://127.0.0.1:5180 npx playwright test e2e/p1-smoke.spec.ts --reporter=list` | **通过（1 passed in 4.5s）** |

---

## 7. 未通过项目
- **无**（P1 全部 11 项验收测试均已真实通过；P0 阶段 `npx @usebruno/cli` 在拉取 npm 包时遇到网络 `ECONNRESET`，已如实记录并作为不选用 Node CLI 执行器的佐证）。

---

## 8. 未验证项目
- 真实外部 LLM API 凭据下的 Pydantic AI 模型调用（P0 使用确定性 `FunctionModel` 测试替身验证工具调用、结构化输出与 SSE 契约，真实外部模型将在 P4 接入凭据后验证）。
- Redis 分布式限流（当前登录失败锁定已落库 PostgreSQL，API 级限流将在 P2 接入接口前按需开启）。

---

## 9. 已知风险
1. 前端打包产物 `index-*.js` 因包含 Ant Design + ProComponents 超过 500kB 提示线，P2/P6 阶段需按路由做 `React.lazy` 懒加载分包。
2. `@ant-design/pro-components` 在 React 18 下安装需 `--legacy-peer-deps`，已在 `frontend/Dockerfile` 中固化。

---

## 10. 下一阶段（P2-P3）准入状态
P0-P1 全部验收门禁已通过，基础架构已冻结并停止扩张，随时可进入 **P2（测试资产、接口管理、测试计划、测试结果、报告和缺陷管理）** 业务开发。
