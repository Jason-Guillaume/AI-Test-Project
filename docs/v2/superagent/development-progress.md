# SuperAgent 工作空间研发进度与基线台账

## 1. 仓库基线快照（P0 初始状态）

| 基线项 | 实测记录 |
| --- | --- |
| 源分支 | `rebuild/v2`（跟踪 `origin/rebuild/v2`） |
| 源提交 SHA | `830a0c83756904226e7b7ceb45a8077fd2eddc02`（`重构双空间前端视觉与业务工作区`） |
| 开发工作分支 | `feature/v2-superagent-workspace`（从 `rebuild/v2` 切出并完整保留原有工作树改动） |
| 初始工作树已有改动 | 29 个已修改文件（+247 / -239 行：关闭自助注册、归档项目鉴权拦截、管理后台路由 `require_platform_admin`、RQ/Scheduler 入口路径修正与对应测试更新）+ 1 个未跟踪 brief 文件 `docs/v2/superagent/SuperAgent-Implementation-Brief.docx`（原样保留） |
| Alembic 迁移 Head | `drop_ai_evaluation_tables`（共 9 个单线迁移，75 张物理表） |
| 后端依赖锁/环境 | `backend/requirements.txt`；本地 venv Python `3.14.5`；关键已装包：`pydantic-ai-slim 2.77.0`、`mcp 2.3.0`、`fastapi 0.141.1`、`sqlalchemy 2.0.54`、`alembic 1.20.0`、`rq 3.0.1`、`playwright 1.64.0`、`schemathesis 4.34.4`、`pytest 9.1.1`、`langfuse 5.0.2` |
| 前端依赖锁/环境 | `frontend/package.json` + `frontend/package-lock.json`（Node `v24.21.0` / npm `11.19.0`）；核心包：`react 18.3.1`、`antd ^5.21.6`、`@ant-design/pro-components ^2.8.10`、`@ant-design/x 1.5.0`、`react-resizable-panels 2.1.9`、`@xyflow/react ^13.0.3`、`monaco-editor 0.58.0`、`echarts ^6.1.0`、`@dnd-kit/*`、`@playwright/test ^1.64.0` |
| 本地基础设施容器 | `atp-v2-postgres` (`127.0.0.1:5433`, `pgvector/pgvector:0.8.0-pg16`, healthy)、`atp-v2-redis` (`127.0.0.1:6380`, `redis:7.4-alpine`, healthy)、`atp-v2-backend` (`8010`)、`atp-v2-rq-worker`、`atp-v2-scheduler`、`atp-v2-frontend` (`5180`) |
| 外部 LLM 凭据现状 | 宿主机环境变量未配置 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `LANGFUSE_*`；本轮验收清晰区分受控模型测试双身（`test_double` + HTTP 协议层故障注入）与真实外部厂商联调（作为凭据缺失验证缺口显式记录） |

### 1.1 基线质量门禁实测结果（`python3 scripts/quality_gate.py`）

- 执行时间：2026-12-02 10:12 CST（在保留 29 个基线未提交改动的状态下运行）
- **通过项（9 / 10）**：
  1. `[PASS]` Ruff 静态检查与复杂度（C901 <= 15）
  2. `[PASS]` Import Linter 架构边界（3 kept, 0 broken）
  3. `[PASS]` 前后端循环依赖检查（后端 15 模块，前端 88 节点）
  4. `[PASS]` 命名、行数、函数长度与豁免校验
  5. `[PASS]` 语法与失效导入检查
  6. `[PASS]` 禁止依赖与许可证台账
  7. `[PASS]` 前后端 OpenAPI 契约一致性
  8. `[PASS]` 前端 TS / ESLint / 单测
  9. `[PASS]` Alembic 升降级与空库初始化
- **基线失败项（1 / 10）**：
  10. `[FAIL]` 后端 pytest 全量回归：`47 passed, 1 error`（104.89s）
      - 失败用例：`tests/test_mock_and_data_factory.py::test_mocking_engine_matching_scenarios_faults_and_isolation`（setup 阶段）
      - 真实根因：`conftest.py` 的 `clean_tables()` 执行 `TRUNCATE TABLE ... RESTART IDENTITY CASCADE` 时，前序测试遗留在 `execution_engine._pool`（`atp-exec` 线程池）中的后台数据库事务仍持有表级 `RowShareLock`，触发 PostgreSQL `DeadlockDetected`。已在 P0 缺陷清单登记，将在 P2 同步修复 `execution_engine` 优雅排空与测试夹具隔离。

---

## 2. 设计资产输入核验与缺失日志

| 预期路径（相对仓库根） | 核验结果 | 说明与补偿措施 |
| --- | --- | --- |
| `docs/design/superagent/DEVELOPMENT.md` | **本地缺失** | 检出提交 `830a0c8` 无 `docs/design/superagent/` 目录；全盘检索 `/Users/a1/Desktop`、`/Users/a1/Downloads`、`/Users/a1/Documents` 及 Spotlight 均未发现 `AI-Test-V2-SuperAgent-Design.zip`。 |
| `docs/design/superagent/README.txt` | **本地缺失** | 同上，已在本文登记明确缺口。 |
| `docs/design/superagent/design-plan.html` | **本地缺失** | 将以任务书内嵌 15 张视觉参考图 + 规范要求为输入，在 P1 产出 `docs/v2/superagent/prototype/index.html` 与设计系统文档。 |
| `docs/design/superagent/prototype.html` | **本地缺失** | 同上，P1 构建完整可交互原型覆盖 15 个参考视图与全部未覆盖路由。 |
| `docs/design/superagent/screens/{home,workbench,plan,tasks,inbox,cases,api,scenario,scripts,knowledge,runs,artifact,team,resources,agent}.png` | **本地目录缺失；任务书内嵌 15 张 PNG 已审阅** | 15 张参考图视觉语义已通过任务书图库完整吸收（青绿 `#0F766E` 主色、左导航+三栏工作台、React Flow 计划图、任务管理、待处理 Inbox、右侧共享 SuperAgent 上下文侧栏、接口调试、场景画布、脚本 Diff、知识库检索、执行分析、产物批次审核、Agent 团队、AI 能力中心与 Agent 详情）；同时在 P1 为全部缺失路由补齐独立参考截图至 `docs/v2/superagent/screenshots/reference/`。 |

---

## 3. 分阶段实施进度与提交台账

| 阶段 | 目标摘要 | 状态 | 阶段提交 ID | 备注 / 下一步 |
| --- | --- | --- | --- | --- |
| **P0** | 基线快照、UI→存储全量能力审计、设计资产核验、39 项上游开源合规调研 | **已完成** | 待本阶段门禁后提交 | 6 份核心审计与矩阵文档落盘 |
| **P1** | 冻结 12 份架构契约文档、交互原型 + 缺失路由参考截图、导航/Token/共享布局与 `PageContext`/`SuperAgentPanel` 骨架 | **进行中** | — | 下一可执行步骤：落盘 12 份设计契约 + 渲染参考截图 + 冻结前后端基础骨架 |
| **P2** | 后端运行时升级（多角色模型/Team/Plan DAG/父子并发 Job/Reviewer/安全暂停恢复/Alembic 迁移） | 待启动 | — | 依赖 P1 冻结契约与迁移设计 |
| **P3** | 协作工作台、持久化 SSE 事件续传、PageContext 服务端校验与人工介入 Inbox | 待启动 | — | 依赖 P2 运行时与事件端点 |
| **P4** | 全业务工作区共享编辑器集成（含脚本多文件工作区、Mock 试跑、数据工厂预览、缺陷/报告修复） | 待启动 | — | 与 P5 解耦并行 |
| **P5** | ArtifactRegistry、结构化产物草稿、乐观锁防覆盖、Monaco/字段 Diff 与幂等业务入库 | 待启动 | — | 依赖 P2 产物契约 |
| **P6** | 我的任务、6 类 AI 资源全生命周期治理、项目维护者授权放行、全链路 Trace 与统一回收站 | 待启动 | — | 依赖 P2/P3/P5 |
| **P7** | 安全/隔离/防重放验证、性能基线对比、全量回归与代码门禁治理 | 待启动 | — | 全模块合入后执行 |
| **P8** | 真实服务 7 条验收旅程、多分辨率/多主题 Playwright 实景截图与最终交付报告 | 待启动 | — | 终验归档 |

---

## 4. 变更、失败与修复日志

- **2026-12-02 10:12**：从 `rebuild/v2` (`830a0c8`) 切出 `feature/v2-superagent-workspace`，完整保留原有 29 个工作树修改。
- **2026-12-02 10:14**：运行基线 `python3 scripts/quality_gate.py`，9/10 通过，定位 `conftest.py` 与 `execution_engine._pool` 间偶发 `TRUNCATE` 死锁。
- **2026-12-02 10:16**：完成全部 39 个上游仓库规范地址、HEAD Commit 与原始 LICENSE 核验；发现并纠正 2 处仓库路径（`dnd-kit/dnd-kit` → `clauderic/dnd-kit`，`MockServer/MockServer` → `mock-server/mockserver`）。
- **2026-12-02 10:21**：完成全仓库后端 15 模块（75 表、269+ 端点）与前端 18 域（33 页面）端到端审计，落盘 P0 全部 6 份核心文档。
- **下一步可执行项**：进入 P1，冻结 12 份架构与协议文档，产出可交互原型 `docs/v2/superagent/prototype/index.html` 与缺失路由参考截图，同步升级前端导航分组与设计 Token。
