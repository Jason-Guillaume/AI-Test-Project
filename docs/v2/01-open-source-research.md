# 01 - 候选开源项目源码审计与选型评估报告

> 所有候选项目均已在隔离临时目录完成实际浅克隆源码审查，未提交至本仓库。严禁仅凭 README 做选型决策。

## 1. 候选项目深度量化对比表

| 候选项目 | 固定 Commit（最新日期） | LICENSE | 主技术栈 | 体积 | 代码文件数（Py / TS-JS / Go） | ORM 表数 | API 路由数 | 测试文件数 | 迁移成本与安全评估 | 最终结论 |
| --- | --- | --- | --- | ---: | --- | ---: | ---: | ---: | --- | --- |
| `fastapi/full-stack-fastapi-template` | `f8c6c14` (2026-11-26) | **MIT** | FastAPI + SQLModel + React | 3.5M | 43 / 109 / 0 | SQLModel | 23 | 11 | 低；不引入 SQLModel 与前端模板，仅复用配置安全校验与 Compose 规范 | **采用规范 (`SOURCE_REUSE`)** |
| `jamofer/testjam` | `c23f676` (2026-11-18) | **MIT** | FastAPI + SQLAlchemy 2 + Alembic + PG + Redis + JS/JSX | 15M | 505 / 300 / 0 | 40 业务表 | 62+ | 112 后端测试 | 中低；含 DNS Pinning SSRF 防护与 `defusedxml` JUnit 导入；缺 `Organization` 隔离；舍弃 JS 前端 | **核心采用后端 (`SOURCE_REUSE`)** |
| `ecamuto/thorotest` | `f388bde` (2026-11-17) | **Commons Clause v1.0** | FastAPI + Alembic | 9.9M | 179 / 95 / 0 | 31 | 148 | 121 | **合规阻塞**：非商业限制条款，禁止源码复用 | **淘汰（仅产品参考）** |
| `chenjigang4167/testhub_platform` | `d75025e` (2026-11-12) | **GNU GPL-3.0** | Django + Vue | — | Django | — | — | — | **合规与技术栈双阻塞**：GPL 强传染性 + Django 冲突 | **淘汰（仅参考）** |
| `GeniusQA/GeniusQA` | `4e03685` (2026-11-11) | **MIT** | FastAPI + Vue | 191M | 427 / 138 / 0 | 173 | 802 | **4** | 整体测试极少且极度膨胀；但 `Ntesterc_data_factory/tools/` 7 个工具文件无 `eval/exec` | **局部提取工具函数 (`SOURCE_REUSE`)** |
| `usebruno/bruno` | `80313f8` (2026-12-01) | **MIT** | Node.js / Electron / TS | 54M | 0 / 3440 / 0 | 0 | 0 | 712 | 跨语言运行需起 Node 子进程且难以复用后端 SSRF 传输层；Schema 设计优秀 | **淘汰为执行器；仅参考 Schema** |
| `schemathesis/schemathesis` | `eacbee4` (2026-12-01) | **MIT** | Python SDK | 140M | 845 / 1 / 0 | 0 | 93 | 283 | 低；原生 Python，与 `httpx` + `GuardedTransport` 无缝融合 | **采用为唯一 API 执行核心 (`SDK_INTEGRATION`)** |
| `httprunner/httprunner` | `47996ed` (2025-08-18) | Apache-2.0 | **Go** (`go.mod`) | — | Go 为主 | 0 | 0 | — | 已全面转向 Go，无 Python 包，引入将导致跨语言协议割裂 | **淘汰** |
| `pydantic/pydantic-ai` | `8085ad7` (2026-11-30) | **MIT** | Python SDK (`pydantic-ai-slim`) | 558M | 2917 / 54 / 0 | 0 | 68 | 1181 | 低；零 LangGraph 依赖，强类型 `deps_type` 权限注入、结构化输出与 SSE 原生支持 | **采用为唯一 Agent SDK (`SDK_INTEGRATION`)** |
| `RuoJi6/ARTEX` | `6bbeac5` (2026-11-27) | **GNU AGPL-3.0** | Go + Next.js | 25M | 5 / 251 / 479 | PG | — | 1 | **合规与技术栈双阻塞**：AGPL 强传染性 + Go/Next.js | **禁止源码复用（仅交互参考）** |
| `ant-design/pro-components` | npm 稳定版 (2026-11-28) | **MIT** | React + TS + Antd 5 | npm 包 | — | 0 | 0 | 完善 | 低；需 `--legacy-peer-deps` 适配 React 18，不引入 Umi | **采用 (`SDK_INTEGRATION`)** |

---

## 2. 重点核实：TestJam 能否作为测试管理源码提供方？

经真实源码审查与 199 项核心测试实测，客观评估如下：

- **显著优于旧项目的方面**：
  1. **技术栈 100% 一致**：FastAPI + SQLAlchemy 2.x + Alembic + PostgreSQL + Redis + pytest，原生支持 Python 3.14；
  2. **代码结构清晰无过度抽象**：无冗余 Manager/Facade 转发层，40 张表覆盖完整测试管理与缺陷管理（对比旧系统 210 张表）；
  3. **安全工程成熟**：`outbound_http.py` 实现一次性 DNS 解析 + 私网拦截 + IP Pinning + 禁重定向防 SSRF；`result_imports.py` 使用 `defusedxml` 防 XXE；`integration_crypto.py` 实现 Fernet 加密；
  4. **测试覆盖度高**：112 个后端测试文件，核心 8 个业务测试套件实测 `199 passed, 0 failed`。
- **不足与必须修改的方面**（绝不原样照搬）：
  1. **缺少 `Organization` 一级多租户隔离** → V2 在 P1 中自建 `organizations` / `organization_members` 并在所有项目级查询中强制校验组织归属；
  2. **前端为 JavaScript/JSX** → 完全舍弃，使用 React 18 + TypeScript strict + Ant Design 5 + ProComponents 重建；
  3. **存在 V2 不需要的边缘表**（如 `project_groups`、`custom_fields`、`version_attachments`、`mentions`）→ 裁剪吸收，控制 V2 总表数在 40–60 预算内；
  4. **`slowapi` 在 Python 3.14 存在弃用告警** → P1 认证锁定直接落库实现，后续限流采用 Redis 滑动窗口。
