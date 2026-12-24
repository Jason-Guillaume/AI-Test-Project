# AI-Test-Project V2 工程总控入口与协作规范

## 0. 项目工作入口（Skill 发现机制）

每次开始项目任务前，先从仓库根目录发现并阅读当前维护的 skill 文档，再开始设计、修改或验证：

```sh
find . -name 'SKILL.md' -not -path './.git/*' -not -path '*/node_modules/*' -not -path '*/.venv/*' | sort
```

核心规范入口：

- [docs/coding-conventions.md](docs/coding-conventions.md) — 编码、命名、行数、复杂度、安全与门禁规范
- [docs/v2/architecture-contracts.md](docs/v2/architecture-contracts.md) — 并行开发模块所有权与公共架构契约
- [docs/source-migration-matrix.md](docs/source-migration-matrix.md) — 开源复用与依赖实现方式台账
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — 第三方许可证与版权声明
- [.agents/skills/scoped-engineering/SKILL.md](.agents/skills/scoped-engineering/SKILL.md) — 改动规模与端到端性能复核指引

---

## 1. 平台定位与强制技术栈

- **架构形态**：模块化单体架构（Modular Monolith），全平台只保留一套认证授权、项目环境、统一执行协议（`Job/TestRun/TestResult/Artifact`）、报告体系、Pydantic AI Agent Runtime 与本地自动化门禁。
- **后端技术栈**：Python 3.11+、FastAPI、SQLAlchemy 2.x、Pydantic 2.x、PostgreSQL 16（pgvector）、Alembic、Redis、pytest。
- **前端技术栈**：React 18、TypeScript strict、Vite、Ant Design 5、Ant Design ProComponents、TanStack React Query、React Router、Axios。
- **沟通与注释语言**：所有对话回复、代码注释、Commit Message、错误提示与 UI 文案统一使用中文。

---

## 2. 不可违反的工程红线

1. **禁止引入 LangGraph**：严禁直接或间接依赖 `langgraph*`，唯一 Agent 框架为 `pydantic-ai-slim`。
2. **禁止开发 AI/ASR/语音评测能力**：不开发 AI 评测、ASR 评测、FunASR 调优、说话人评测（禁止引入 `jiwer`、`funasr` 等依赖）。
3. **纯本地流水线执行**：流水线只允许平台内部本地 Runner 执行，禁止接入 Jenkins、Dagu、云效或其他外部 CI 平台。
4. **禁止虚假实现**：禁止用 Mock、固定成功状态、空实现或降低断言冒充真实功能与测试通过。
5. **分支与数据库隔离**：严禁覆盖或强推 `main` 分支，严禁连接或修改旧生产数据库。
6. **许可证合规**：严禁复制 AGPL、GPL、Commons Clause 或无明确许可证的源码（如 ARTEX、TestHub、Thorotest、MeterSphere）。

---

## 3. 并行开发边界与合入机制

- 详细模块所有权与接口契约见 [docs/v2/architecture-contracts.md](docs/v2/architecture-contracts.md) 与 `backend/app/core/contracts.py`。
- 各领域 Agent **仅允许修改自身负责的目录**；全局路由注册（`backend/app/main.py`）、依赖清单（`backend/requirements.txt`、`frontend/package.json`）、数据库迁移链（`backend/alembic/versions/`）、公共配置与公共内核（`backend/app/core/`）由基础架构负责人统一审核合入。
- 领域 Agent 如需变更数据库表结构，只提交本模块 `models.py` 与变更说明，由基础架构负责人统一生成和验证 Alembic 迁移。

---

## 4. 代码质量与本地自动化门禁

代码治理硬标准（详见 [docs/coding-conventions.md](docs/coding-conventions.md)）：

- 禁止正式源码使用阶段名（`phase`/`p0`..`p7`）、无业务意义的顺序编号（`01`..`09`）、临时名称（`new`/`old`/`final`/`temp`/`optimized`/`part1`）。
- Python 手写业务文件 <= 400 行；React 页面 <= 300 行；React 组件 <= 250 行；普通函数 <= 80 行；圈复杂度 <= 15。
- 严禁直接修改已发布的 Alembic `revision`、`down_revision` 与迁移语义。

> **当前门禁状态（2026-12-24 更新）**：已按用户要求关闭 Ruff 与提交前强制门禁（`scripts/quality_gate.py` 中 `ENABLE_QUALITY_GATE = False`、`ENABLE_RUFF = False`，`backend/pyproject.toml` 已设 `ignore = ["ALL"]`，`.pre-commit-config.yaml` 已清空 `repos`）。日常修改代码**无需**执行 `python3 scripts/quality_gate.py`；仅在需要时通过 `ENABLE_QUALITY_GATE=1 python3 scripts/quality_gate.py` 或 `--force` 手动触发。
