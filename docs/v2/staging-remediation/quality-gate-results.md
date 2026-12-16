# 全量本地质量门禁报告（同 SHA `fd32ba8`）

- **测试代码 SHA（不可变）**：`fd32ba8726e5a70063adef80dfa3d41b3ecb8ddb`
- **分支**：`fix/staging-d01-d02-remediation`
- **执行命令**：`caffeinate -i python3 -u scripts/quality_gate.py`
- **完成时间（UTC）**：`2026-12-16T03:55:51Z`
- **总耗时**：`18m51s`（其中全量后端 pytest `1062.04s`）
- **退出码**：`0`（**11/11 PASS**）
- **原始日志本地路径**：`/Users/a1/.gemini/antigravity/brain/85162e5e-4bd5-42d7-bba1-e3a9957927dc/scratch/quality_gate_fd32ba8_run2.log`

---

## 11 项门禁明细

| 序号 | 门禁项 | 结果 | 摘要 |
|---|---|---|---|
| 1 | Ruff 静态检查与复杂度 | **PASS** | `All checks passed!` |
| 2 | Import Linter 架构边界 | **PASS** | `Contracts: 3 kept, 0 broken.` |
| 3 | 前后端循环依赖检查 | **PASS** | 后端模块 15 个，前端节点 257 个，0 循环依赖 |
| 4 | 命名、行数、函数长度与豁免校验 | **PASS** | 文件命名、物理行数、函数长度、Alembic 版本号与豁免表全部通过 |
| 5 | 语法与失效导入检查 | **PASS** | 全仓库 Python 语法与失效导入检查通过 |
| 6 | 禁止依赖与许可证台账 | **PASS** | 禁止依赖、违禁能力与开源许可证台账检查通过 |
| 7 | 前后端 OpenAPI 契约一致性 | **PASS** | 实时 OpenAPI、仓库契约与 TypeScript 生成类型一致 |
| 8 | 前端 TS/ESLint/单测/生产构建 | **PASS** | TypeScript、ESLint、单元测试与生产构建全部通过 |
| 9 | 生产部署契约与配置校验 | **PASS** | 模板一致性、两种容量配置、缺失/无效凭据、网络边界检查全部通过 |
| 10 | Alembic 升降级与空库初始化 | **PASS** | 单一 head `harden_knowledge_summaries_idx`，空库初始化与 upgrade/downgrade/re-upgrade 全通过 |
| 11 | 后端 pytest 全量回归 | **PASS** | **`381 passed, 0 failed, 0 skipped`**（17 warnings，in `1062.04s`） |

---

## 与原基线 `ef24004` 对比
- **测试用例数**：`374 passed` -> **`381 passed`**（净增 7 项：D01 6 项 + D02 1 项，原 374 项零删减、零跳过）。
- **数据库结构与迁移**：保持 103 张数据库表（102 张 ORM 模型表 + `alembic_version`），保持单一 Alembic head `harden_knowledge_summaries_idx`，0 迁移变更。
- **依赖版本**：`backend/requirements.txt`、`frontend/package.json` 均无变更。
- **附注（首次全量门禁偶发抖动记录）**：首次运行 `quality_gate.py` 时门禁 1-10 全通过，门禁 11 中 `tests/test_execution_engine.py::test_execution_engine_concurrency_priority_dependency_approval_and_recovery` 在依赖级联失败断言出现 1 次高负载时序抖动（380 passed, 1 failed）；单测复测 4.77s 通过，且在未修改任何代码的同一 SHA `fd32ba8` 上重新执行完整 `quality_gate.py` 获得 11/11 全通过（381 passed, 0 failed, exit code 0）。
