# AI-Test-Project V2 最终架构说明书

## 1. 架构总览

AI-Test-Project V2 在 `rebuild/v2` 分支完成全量替换式重构，采用**模块化单体架构（Modular Monolith）**，严格遵守技术栈约束与“全平台唯一一套核心基础设施”原则：

- **后端主栈**：Python 3.12（Docker）/ 3.14（本地验证）、FastAPI、SQLAlchemy 2.x、Pydantic 2.x、PostgreSQL 16、Alembic、Redis 7、pytest。
- **前端主栈**：React 18、TypeScript strict、Vite 8、Ant Design 5、Ant Design ProComponents、TanStack React Query、React Router 6、Axios、`openapi-typescript`。
- **Agent 核心框架**：唯一采用 **Pydantic AI**（`pydantic-ai-slim[openai]`），**彻底清除并禁止 LangGraph**（含直接和间接依赖）。
- **统一底座**：全平台仅存在一套用户与 RBAC 权限体系、一套组织/项目/环境隔离体系、一套统一执行引擎（`execution`）、一套测试结果协议、一套报告体系、一套凭据加密体系、一套 Agent Runtime 与 LLM 模型中心。

## 2. 后端模块划分

```text
backend/app/
  core/                # 配置、数据库事务、JWT/密码/凭据加密、RBAC、SSRF Guard、可观测(Langfuse)、审计
  modules/
    system/            # 用户、登录锁定、Token 吊销、API Token、系统审计日志
    projects/          # 组织、项目、环境、凭据、组织/项目成员与角色
    execution/         # 平台唯一执行任务队列、幂等锁、非幂等防重试策略、统一结果协议
    api_testing/       # 接口集合/定义/用例、OpenAPI/Excel/curl 导入、Schemathesis 契约与 httpx 执行
    test_management/   # 测试用例(手工/API/UI/脚本)、版本快照、评审、测试套件、测试计划、业务场景
    defects/           # 缺陷管理、匿名分享 Token(飞书分享)、外部评审状态回写
    reports/           # 统一测试报告聚合、HTML/JSON 导出、历史趋势
    data_factory/      # 复用 GeniusQA 7 个工具模块(XXE 加固) + Faker 批量数据生成
    web_testing/       # Playwright Python Web UI 自动化步骤执行与截图归档
    mocking/           # 动态 Mock 规则与运行期路由匹配
    automation/        # CI 流水线(Jenkins/Dagu/云效)、Jenkins MCP SSE/数组兼容解析、Git Smart HTTP
    security_testing/  # 授权范围校验 + 安全基线/Header/SSL/OWASP ZAP 适配扫描
    agents/            # Pydantic AI Runtime、LLM 模型中心、6 预设 Agent、14 平台 Tool、文件型 Skill、MCP、审批与用例生成闭环
    knowledge/         # 项目隔离混合检索 RAG 知识库(带 UNTRUSTED_KNOWLEDGE 隔离边界)
    ai_evaluation/     # LLM/Agent/RAG/ASR(JiWER CER/WER)/说话人(RTTM DER)/FunASR 调优/AI 安全评测
```

### 模块边界与依赖铁律
1. 跨模块调用一律通过公开 `service.py` 接口或统一事件/执行服务，不跨模块直接操作其他模块的 ORM 表写入逻辑。
2. `agents` 模块不拥有独立执行器、独立数据库管理或独立报告引擎，所有工具调用均复用 `api_testing`、`test_management`、`defects`、`execution`、`knowledge`、`reports` 已有服务并继承当前用户权限上下文。
3. 所有大文件、截图、报告正文走文件系统存储（`backend/data/artifacts`），PostgreSQL 仅存元数据与路径指针。

## 3. 前端统一架构

```text
frontend/src/
  api/                 # Axios 客户端、openapi-typescript 自动生成 schema.d.ts、按阶段聚合 API 模块
  auth/                # AuthContext、RequireAuth、RequireAdmin、Token 刷新与退出吊销
  components/          # 统一 PageShell、StatusView(Loading/Empty/Error)、ProjectSelector
  layouts/             # ProLayout 统一主框架(菜单、顶栏用户信息、全局切换)
  pages/               # 16 个路由页全部 React.lazy 懒加载，统一使用 ProTable/ProForm/ModalForm/DrawerForm/ProCard
```

## 4. 部署与运行拓扑

Docker Compose (`docker-compose.v2.yml`) 编排 4 个隔离服务，与旧系统端口和数据库完全隔离：

| 服务 | 容器名 | 宿主机端口 | 说明 |
| --- | --- | --- | --- |
| PostgreSQL 16 | `atp-v2-postgres` | `5433` | 独立 V2 库 `testplatform_v2`（严禁接触旧库 `testplatform_dev`） |
| Redis 7 | `atp-v2-redis` | `6380` | 限流、Token 黑名单/缓存与任务辅助 |
| FastAPI Backend | `atp-v2-backend` | `8010` | 启动时自动 `alembic upgrade head`，提供 `/healthz` `/readyz` `/api/v1/*` |
| Nginx Frontend | `atp-v2-frontend` | `5180` | 静态托管 Vite 产物并反向代理 `/api/` 至 `backend:8001` |
