# AI-Test-Project 全仓库工程规范与代码治理扫描报告

> **扫描基线**：`rebuild/v2` 最新提交 `229d859`  
> **工作分支**：`refactor/platform-foundation`  
> **扫描范围**：全仓库 653 个 Git 跟踪文件（含后端、前端、迁移、脚本、测试、文档与 CI 配置）

---

## 1. 全仓库文件分布概览

| 顶层目录 | 跟踪文件数 | 现状评估 |
| --- | ---: | --- |
| `backend/` | 145 | 核心 V2 代码位于 `backend/app/`，但残留大量旧版 `acceptance/`、`alembic_support/`、`integration_tests/`、`regression_tests/` 及失效脚本 |
| `frontend/` | 48 | 主体已迁移至 React 18 + TS + AntD 5，存在阶段命名客户端文件（`p2p3.ts`、`p4p5.ts`）、违禁 `AiEvaluation` 页面与超长页面 |
| `docs/` | 431 | `docs/v2/` 26 篇，`docs/legacy/` 403 篇（历史归档），根目录 `docs/coding-conventions.md` 仍停留在旧版架构 |
| `scripts/` | 5 | `automation_callback.py`、`automation_run_tests.py`、`e2e_case_generation.sh` 残留云效/旧架构耦合 |
| `skills/` | 3 | 3 份有效测试方法论 Skill |
| `.agents/` / `.claude/` / `.github/` | 7 | `.claude/workflows/*.js` 与 `.claude/skills/develop-this-project/SKILL.md` 为旧版规范 |
| 根目录文档与配置 | 14 | 残留旧版治理报告（`CHANGELOG_REMEDIATION.md`、`PRODUCTION_ACCEPTANCE_CHECKLIST.md`、`QUALITY_REMEDIATION_REPORT.md`、`REGRESSION_TEST_REPORT.md`）与重复 Compose 文件 |

---

## 2. 物理行数与复杂度超标清单（基线扫描）

### 2.1 Python 业务文件超过 400 行

| 行数 | 文件路径 | 分类与治理决策 |
| ---: | --- | --- |
| 953 | `backend/app/modules/data_factory/tools/random_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 752 | `backend/app/modules/system/service.py` | **公共底座核心，立即按职责拆分为 5 个独立服务模块** |
| 725 | `backend/app/modules/test_management/service.py` | 业务模块，移交测试业务 Agent 按领域拆分（暂登记过渡基线） |
| 715 | `backend/scripts/import_spreadsheet_assets.py` | **旧版失效脚本（import `app.features.*`），直接清理** |
| 708 | `backend/app/modules/projects/service.py` | **公共底座核心，立即按职责拆分为 5 个独立服务模块** |
| 617 | `backend/app/modules/api_testing/service.py` | 业务模块，移交测试业务 Agent 拆分（暂登记过渡基线） |
| 611 | `backend/app/modules/data_factory/tools/test_data_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 607 | `backend/app/modules/data_factory/tools/json_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 563 | `backend/app/modules/data_factory/tools/encoding_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 516 | `backend/app/modules/data_factory/tools/encryption_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 507 | `backend/app/modules/data_factory/tools/crontab_tools.py` | 第三方复用源码（GeniusQA MIT），登记例外 |
| 416 | `backend/app/modules/defects/service.py` | 业务模块，移交测试业务 Agent 拆分（暂登记过渡基线） |

### 2.2 前端 TS/TSX 文件超过阈值（页面 > 300 行 / 组件 > 250 行）

| 行数 | 文件路径 | 分类与治理决策 |
| ---: | --- | --- |
| 10138 | `frontend/src/api/schema.d.ts` | OpenAPI 自动生成文件，登记例外 |
| 508 | `frontend/src/pages/Projects/index.tsx` | **公共底座页面，立即按 Tab 职责拆分为独立子组件（每文件 < 250 行）** |

### 2.3 公共底座高复杂度函数（CC > 15）

- `backend/app/core/deps.py:39 get_auth_context`（CC=16）：拆分为 `_authenticate_api_token` 与 `_authenticate_jwt`，复杂度降至 <= 8。

---

## 3. 命名规范问题清单

1. **前端阶段命名文件**：
   - `frontend/src/api/p2p3.ts` → 重命名为 `frontend/src/api/testing.ts`
   - `frontend/src/api/p4p5.ts` → 重命名为 `frontend/src/api/aiWorkspace.ts`（并移除 AI 评测接口）
   - `frontend/e2e/p1-smoke.spec.ts` → 重命名为 `frontend/e2e/foundation-smoke.spec.ts`
2. **后端测试阶段与序号命名文件**：
   - `backend/tests/test_01_foundation_and_auth.py` → `backend/tests/test_foundation_auth.py`
   - `backend/tests/test_02_rbac_and_isolation.py` → `backend/tests/test_rbac_isolation.py`
   - `backend/tests/test_03_p2_p3_e2e_workflows.py` → `backend/tests/test_testing_workflows.py`
   - `backend/tests/test_04_p4_p5_agents_and_ai_eval.py` → `backend/tests/test_agents_and_knowledge.py`（移除 AI 评测断言）
   - `backend/tests/test_05_p6_p7_governance_and_security.py` → `backend/tests/test_platform_governance_security.py`
3. **Alembic 已发布历史迁移**：
   - `0001_v2_baseline.py`、`0002_p2_p3_testing_*.py`、`0003_p4_p5_ai_*.py` 为已执行迁移链，严格遵守「不得直接修改已执行 revision / down_revision 和迁移语义」原则，保留原文件并登记为已发布迁移例外；后续新增迁移严格采用「真实变更动作 + 业务实体」命名（例如 `add_foundation_soft_delete_and_indexes.py`）。

---

## 4. 循环依赖与跨模块边界违规

| 违规类型 | 详情 | 根因与修复 |
| --- | --- | --- |
| **直接循环依赖** | `system` ↔ `projects` | `system/service.py` 的 `AuditService.get_overview()` 直接 `from app.modules.projects.models import Project, ProjectMember`。修复：将 `/dashboard/overview` 聚合逻辑迁移至 `projects/services/overview_service.py` 并由 `projects/router.py` 暴露（保持路由路径 `/api/v1/dashboard/overview` 100% 兼容），彻底消除 `system -> projects` 反向依赖。 |
| **N+1 查询隐患** | `projects/service.py:list_projects` | 循环逐条调用 `require_project_role` 产生 N+1 SQL。修复：批量查询当前用户在目标组织与项目中的角色映射。 |
| **路径穿越边界漏洞** | `core/storage.py` | 使用 `str(target).startswith(str(root))` 存在同前缀目录逃逸风险（如 `/data/artifacts_evil`）。修复：改用 `Path.is_relative_to(root)` 严格校验。 |
| **审计脱敏缺失** | `system/service.py:record_audit` | `detail` 字段直接写入 JSONB，未递归脱敏敏感键（`password`、`token`、`secret`、`api_key`、`authorization`）。修复：新增 `app/core/redaction.py` 并在 `record_audit` 入口自动脱敏。 |

---

## 5. 违禁能力与历史残留清单

| 类别 | 涉及文件 / 依赖 | 处置措施 |
| --- | --- | --- |
| **违禁 AI/ASR/FunASR/说话人评测** | `backend/app/modules/ai_evaluation/`、`frontend/src/pages/AiEvaluation/`、`backend/requirements.txt` 中的 `jiwer` | 从 `main.py`、`alembic/env.py`、`App.tsx`、`AppLayout.tsx`、`aiWorkspace.ts` 移除路由/页面/依赖并删除源码目录（保留历史迁移不破坏库表兼容） |
| **违禁外部 CI 平台（Jenkins/Dagu/云效）** | `backend/app/modules/automation/{models,router,service}.py`、`backend/integration_tests/test_dagu_integration.py`、`scripts/automation_callback.py` | 收敛 `automation` 模块仅支持 `provider="local"` 本地执行器，删除外部 Jenkins/Dagu/云效集成代码与失效回调脚本 |
| **旧架构失效代码与脚本** | `backend/acceptance/*`（15 个）、`backend/alembic_support/*`（4 个）、`backend/integration_tests/*`（2 个）、`backend/regression_tests/*`（1 个）、`backend/scripts/` 下 9 个旧脚本（均 import 已删除的 `app.features.*` / `app.shared.*`） | 全部清理，仅保留 V2 有效脚本（`seed_admin.py`、`export_openapi.py`、`etl_legacy_to_v2.py`） |
| **过时规范文档** | `AGENTS.md`、`backend/AGENTS.md`、`frontend/AGENTS.md`、`docs/coding-conventions.md`、根目录 4 份旧版治理报告 | 重写全部规范文档以对齐当前真实 V2 架构，清理根目录过时报告 |
