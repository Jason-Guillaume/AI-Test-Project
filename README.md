# AI-Test-Project V2（SuperAgent 协作测试开发平台）

> 当前交付分支：`feature/v2-superagent-workspace`（基于 `rebuild/v2` `@ 830a0c8` 演进；严禁覆盖旧系统 `main` 分支或连接旧数据库 `testplatform_dev`）。

## 项目简介

AI-Test-Project V2 是一个采用**模块化单体架构**的现代化测试开发与人机协同平台，围绕“手工与 AI 同空间协同、统一执行底座、严格架构边界、零 LangGraph 轻量运行时”原则构建：

- **后端**：Python 3.11+、FastAPI、SQLAlchemy 2.x、Pydantic 2.x、PostgreSQL 16（pgvector 混合检索）、Alembic（单一迁移链，85 张物理表与 ORM 100% 一致）、Redis 7 / RQ、APScheduler、pytest。
- **前端**：React 18、TypeScript strict、Vite 8、Ant Design 5、Ant Design ProComponents、`@ant-design/x`、`react-resizable-panels`、`@xyflow/react`、Monaco Editor、ECharts、TanStack React Query、React Router 6、Axios、`openapi-typescript`。
- **SuperAgent 协作运行时**：唯一采用 **`pydantic-ai-slim`**（严禁 LangGraph、严禁 AI/ASR/说话人评测、严禁外部 CI），支持 `Supervisor -> 可选 Planner(DAG) -> 单层并发角色 Worker 池(15 角色模板) -> 独立 Reviewer 复审 -> 人工审核幂等入库` 全闭环，提供持久化游标 SSE 断线续传、`PageContext` 服务端二次鉴权、持久化人工介入 Inbox、多文件 Monaco 自动化脚本工作区、6 类 AI 能力中心与全链路 Trace。

## 核心平台能力一览

| 能力域 | 核心能力 |
| --- | --- |
| **SuperAgent 协作工作台** | 新建任务（`execute` / `plan_first` / `direct`）、三栏可缩放工作台、非阻塞 Supervisor 对话、React Flow 版本化 DAG 计划图与修订、Worker 并发监控与单节点隔离控制、持久化人工介入收件箱（4 类事项）、我的任务与重启恢复 |
| **结构化产物与共享编辑器** | 复用各域编辑器的 `ArtifactRegistry`、独立 Reviewer 复审报告、人工乐观锁防覆盖（409 冲突拦截）、AI 独立建议 Diff 与字段/条目级选择性采纳、版本回滚、按子集幂等写入真实业务 Service |
| **全栈测试业务工作区** | 需求与测试点、测试用例（含版本历史与 Diff）、测试计划、接口管理与调试、业务场景画布、Web UI 自动化、安全测试、多文件 Monaco 脚本工作区（乐观锁/Diff/回滚/受控真实 `pytest` 运行）、本地流水线、Mock 服务（含干跑试跑）、数据工厂（含模板预览与生产环境拦截）、pgvector 混合检索知识库、缺陷管理与受控匿名分享、统一测试报告与 Allure、统一回收站 |
| **AI 能力中心与权限治理** | 组织级供应商与模型中心（跨厂商角色路由 + 3 项能力探测 + 估算/真实成本拆分）、Agent 团队、Agent 编排与沙箱调试、文件型 Skill 仓库、平台工具目录与调用审计、MCP 服务及单工具开关；项目 `owner` 可在项目设置独立治理本项目 AI 团队与查看全链路 AI Trace |

## 快速启动

### 方式一：隔离 Docker Compose V2 全栈（推荐）

```sh
# 1. 启动并构建隔离的 V2 全栈（PostgreSQL 5433 / Redis 6380 / Backend 8010 / Frontend 5180）
docker compose -f docker-compose.v2.yml up -d --build

# 2. 执行 Alembic 迁移至最新单一 Head（add_superagent_workspace_tables）
docker exec atp-v2-backend alembic upgrade head

# 3. 初始化平台管理员（禁止默认弱密码）
docker exec atp-v2-backend python scripts/seed_admin.py \
  --username admin \
  --email admin@example.com \
  --password '请替换为强密码'
```

启动后访问前端：`http://127.0.0.1:5180`，后端健康检查：`http://127.0.0.1:8010/healthz` 与 `/readyz`。

### 方式二：本地源码开发与全量质量门禁

```sh
# 1. 后端迁移与启动（在 backend/.env 配置隔离 DATABASE_URL、REDIS_URL 与 LOCAL_WORKSPACE_ALLOWED_ROOTS）
cd backend && .venv/bin/alembic upgrade head && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload

# 2. 前端开发启动
cd frontend && npm ci && npm run dev

# 3. 提交前必须运行并通过 10 项本地工程质量门禁
python3 scripts/quality_gate.py
```

## 文档总导航

### SuperAgent 协作工作空间专题文档（最新）

- [SuperAgent 文档总索引](docs/v2/superagent/README.md)
- [最终交付报告](docs/v2/superagent/final-delivery.md)
- [研发进度与基线台账](docs/v2/superagent/development-progress.md)
- [产品与冻结架构契约（12 份）](docs/v2/superagent/product-architecture.md)
- [测试计划](docs/v2/superagent/test-plan.md) · [验收测试结果与性能基线](docs/v2/superagent/test-results.md) · [已知限制与验证缺口](docs/v2/superagent/known-issues.md)
- [可交互原型（38 视图）](docs/v2/superagent/prototype/index.html) · [实机浏览器截图证据（32 张）](docs/v2/superagent/screenshots/actual/)

### 平台规范、合规与基础运维文档

- [编码与门禁规范](docs/coding-conventions.md) · [模块所有权与架构契约](docs/v2/architecture-contracts.md)
- [开源源码复用台账](docs/source-migration-matrix.md) · [第三方许可证声明](THIRD_PARTY_NOTICES.md)
- [部署与运维指南](docs/v2/deployment-guide.md) · [用户使用手册](docs/v2/user-guide.md)
