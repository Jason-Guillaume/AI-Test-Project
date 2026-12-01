# AI-Test-Project V2（AI 测试开发平台）

> 当前分支：`rebuild/v2`（基于 `origin/main` 提交 `f1cc22d` 的全量替换式重构版本，严禁覆盖旧系统 `main` 分支与旧数据库 `testplatform_dev`）。

## 项目简介

AI-Test-Project V2 是一个采用**模块化单体架构**的现代化 AI 测试开发平台，围绕“统一底座、精简模型、源码合规复用、零 LangGraph 轻量 Agent”原则重构而成：

- **后端**：Python 3.12+、FastAPI、SQLAlchemy 2.x、Pydantic 2.x、PostgreSQL 16、Alembic、Redis 7、pytest。
- **前端**：React 18、TypeScript strict、Vite 8、Ant Design 5、Ant Design ProComponents、TanStack React Query、React Router 6、Axios、`openapi-typescript`。
- **Agent 与 AI 评测**：唯一采用 **Pydantic AI**（零 LangGraph），覆盖 LLM 模型中心、6 预设 Agent、14 平台 Tool、文件型 Skill、MCP 接入、人工审批门禁、混合检索 RAG 以及 LLM/Agent/RAG/ASR(JiWER)/FunASR 调优/说话人(RTTM DER)/AI 安全评测。

## 重构量化成果一览

| 指标 | 旧系统 (`f1cc22d`) | V2 (`rebuild/v2`) | 优化幅度 |
| --- | --- | --- | --- |
| 后端核心代码 (`backend/app`) | 792 文件 / 115,811 LOC | **92 文件 / 15,106 LOC** | **-87.0%** |
| 前端手写代码 (`frontend/src`) | 294 文件 / 61,244 LOC | **28 文件 / 3,835 LOC** | **-93.7%** |
| 数据库物理业务表 | 210 张（ORM 302 张） | **53 张（ORM 53 张，100% 一致）** | **-74.8%** |
| Alembic 迁移脚本 | 114 个 | **3 个** | **-97.4%** |
| 前端入口主包体积 | ~1,958 kB | **357.18 kB（gzip 112.17 kB）** | **-81.8%** |

## 快速启动（Docker Compose V2）

```sh
# 1. 启动隔离的 V2 全栈（PostgreSQL 5433 / Redis 6380 / Backend 8010 / Frontend 5180）
docker compose -f docker-compose.v2.yml up -d --build

# 2. 初始化平台管理员（禁止默认弱密码）
docker exec atp-v2-backend python scripts/seed_admin.py \
  --username admin \
  --email admin@example.com \
  --password '请替换为强密码'
```

启动后访问前端：`http://127.0.0.1:5180`，后端健康检查：`http://127.0.0.1:8010/healthz` 与 `/readyz`。

## V2 架构与最终交付文档导航

- **架构与合规**：
  - [最终架构说明书](docs/v2/final-architecture.md)
  - [开源源码复用报告](docs/v2/source-reuse-report.md)
  - [源码迁移台账](docs/source-migration-matrix.md)
  - [第三方许可证声明](THIRD_PARTY_NOTICES.md)
- **治理与验证报告**：
  - [数据库治理报告](docs/v2/database-governance-report.md)
  - [后端治理与测试报告](docs/v2/backend-validation-report.md)
  - [前端统一与验证报告](docs/v2/frontend-validation-report.md)
  - [Agent 与 AI 评测验证报告](docs/v2/agent-validation-report.md)
  - [安全治理报告](docs/v2/security-report.md)
  - [端到端 E2E 回归报告](docs/v2/e2e-report.md)
  - [旧系统 vs V2 量化对比报告](docs/v2/legacy-vs-v2-comparison.md)
- **运维、使用与风险**：
  - [部署与运维指南](docs/v2/deployment-guide.md)
  - [用户使用手册](docs/v2/user-guide.md)
  - [已知问题与待实测项](docs/v2/known-issues.md)
