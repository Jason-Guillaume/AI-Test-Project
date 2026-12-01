# AI-Test-Project 基础架构与全平台工程治理交付报告

> **交付分支**：`refactor/platform-foundation`（基于 `rebuild/v2` 最新提交 `229d859`）  
> **独立工作树**：`/Users/a1/Desktop/ai-test-project-platform-foundation`  
> **定位**：全平台公共底座基线提交与并行开发契约（供各领域 Agent 拉取/对接，后续按顺序集成）

---

## 1. 交付物索引

| 交付项 | 路径 | 说明 |
| --- | --- | --- |
| **并行开发公共架构契约** | `docs/v2/architecture-contracts.md`、`backend/app/core/contracts.py` | 覆盖模块所有权清单、权限上下文、Job/TestRun/TestResult/Artifact/Report、本地 Runner 与取消令牌、业务场景、Agent Tool、RAG 检索引用、软删除/回收站/通知、前后端 API 契约 |
| **工程编码与命名规范** | `docs/coding-conventions.md`、`AGENTS.md`、`backend/AGENTS.md`、`frontend/AGENTS.md` | 全面重写并对齐 V2 模块化单体架构、命名红线、行数/复杂度上限、Alembic 规范与安全红线 |
| **全仓库代码治理扫描报告** | `docs/v2/repo-governance-audit.md` | 653 个跟踪文件的结构、超长文件、高复杂度函数、命名违规、循环依赖与历史残留完整审计 |
| **开源依赖与许可证台账** | `docs/source-migration-matrix.md`、`THIRD_PARTY_NOTICES.md` | 剔除 `jiwer` 与外部 CI 条目，补齐 `Ruff`（MIT）与 `Import Linter`（BSD-2-Clause）台账 |
| **本地自动化质量门禁** | `scripts/quality_gate.py`、`scripts/quality_gate_exceptions.json`、`backend/pyproject.toml`、`.pre-commit-config.yaml` | 9 项全本地可执行门禁，零外部 CI 依赖 |
| **数据库可逆迁移** | `backend/alembic/versions/drop_ai_evaluation_tables.py` | 保留历史已发布迁移 `0001`–`0003` 不变，新增具名可逆迁移清理 3 张下线评测表，物理表与 ORM 50/50 精确一致 |

---

## 2. 公共底座核心改造清单

1. **核心内核增强（`backend/app/core/`）**：
   - 新增 `auth_deps.py` 拆分用户认证与组织级 RBAC（与 `deps.py` 项目级 RBAC 解耦），彻底消除 `system -> core.deps -> projects.models` 的间接传递依赖，同时将 `get_auth_context` 圈复杂度从 16 降至 <= 8。
   - 新增 `contracts.py` 定义全平台 9 大并行开发契约类型与协议（含 `ProjectContext`、`TaskCancellationToken`、`LocalRunnerRequest/Result`、`ScenarioStepSpec`、`AgentToolSpec`、`RagCitation`、`RecycleBinItem`、`NotificationEvent`）。
   - 新增 `redaction.py` 实现递归敏感字段脱敏并在 `record_audit` 中自动生效，防止明文密码/Token/API Key 落入审计 JSONB。
   - 新增 `soft_delete.py` 统一软删除混入、过滤辅助与恢复契约；补齐 `POST /organizations/{organization_id}/restore` 与 `POST /projects/{project_id}/undelete`。
   - 加固 `storage.py`：将前缀字符串判断替换为 `Path.is_relative_to(root)` 修复同前缀目录逃逸漏洞，补齐 `read_artifact_bytes` / `delete_artifact_file`。
   - 增强 `database.py`：新增 `transaction_scope(db)` 显式事务边界上下文管理器。
2. **超长服务与页面按职责拆分**：
   - `backend/app/modules/system/service.py`（752 行）拆分为 `services/{auth,user,organization,api_token,audit}_service.py` + 20 行导出门面，彻底消除 `system <-> projects` 循环依赖。
   - `backend/app/modules/projects/service.py`（708 行）拆分为 `services/{project,environment,credential,authorized_target,overview}_service.py` + 20 行导出门面，并修复 `list_projects` N+1 角色查询。
   - `frontend/src/pages/Projects/index.tsx`（508 行）拆分为主页面（189 行）+ 4 个独立标签页子组件（每组件 <= 105 行）。

---

## 3. 违禁能力与旧代码清理报告

- **移除违禁 AI/ASR/FunASR/说话人评测**：删除 `backend/app/modules/ai_evaluation/`、`frontend/src/pages/AiEvaluation/`、`backend/requirements.txt` 中的 `jiwer`，移除 `agents/service.py` 中的 `ai-evaluator` 预置，并新增可逆迁移 `drop_ai_evaluation_tables.py`。
- **收敛为纯本地流水线执行**：移除 `backend/app/modules/automation/` 中的 Jenkins/Dagu/云效 Provider 与 `parse_jenkins_mcp_payload`，强制 `provider="local"`，非 `local` 请求直接返回 422/400。
- **清理旧架构失效残留（共 35 个文件）**：
  - `backend/acceptance/`（15 个）、`backend/alembic_support/`（4 个）、`backend/integration_tests/`（2 个）、`backend/regression_tests/`（1 个）；
  - `backend/scripts/` 下 9 个引用已删除 `app.features.*` 的失效脚本；
  - `scripts/{automation_callback.py,automation_run_tests.py,e2e_case_generation.sh}`；
  - 根目录 4 份旧版整改报告（`CHANGELOG_REMEDIATION.md`、`PRODUCTION_ACCEPTANCE_CHECKLIST.md`、`QUALITY_REMEDIATION_REPORT.md`、`REGRESSION_TEST_REPORT.md`）。
- **阶段/序号命名清理**：重命名 `p2p3.ts` → `testing.ts`、`p4p5.ts` → `aiWorkspace.ts`、`p1-smoke.spec.ts` → `foundation-smoke.spec.ts`、`test_01..05_*.py` → 按业务域命名。

---

## 4. 数据库迁移验证报告

- **迁移链状态**：单一 head `drop_ai_evaluation_tables`（`0001_v2_baseline` → `0002_p2_p3_testing` → `0003_p4_p5_ai` → `drop_ai_evaluation_tables`）。
- **历史兼容保障**：未修改任何已发布的 `0001`–`0003` 迁移 `revision`、`down_revision` 与 DDL 语义。
- **独立隔离库实测**：在 `atp-v2-postgres` 的独立测试库 `testplatform_foundation_test` 上完整执行：
  1. 空库重置 → `alembic heads`（确认单一 head）
  2. `alembic upgrade head`（成功建 50 张表）
  3. `alembic downgrade -1`（成功回滚重建 3 张评测表）
  4. `alembic upgrade head`（再次升级至 50 张表，与 SQLAlchemy `Base.metadata` 50/50 精确一致）

---

## 5. 真实测试与本地门禁验收日志

执行命令：

```bash
TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_foundation_test" \
  python3 scripts/quality_gate.py
```

实测结果（全部 9/9 PASS，退出码 0）：

```text
[PASS] 1. Ruff 静态检查与复杂度        — All checks passed! (含 C901 <= 15)
[PASS] 2. Import Linter 架构边界       — Contracts: 3 kept, 0 broken.
[PASS] 3. 前后端循环依赖检查           — 后端模块 13 个，前端节点 28 个，0 循环
[PASS] 4. 命名、行数与函数长度         — 全部通过（例外已显式登记）
[PASS] 5. 语法与失效导入检查           — 全仓库通过
[PASS] 6. 禁止依赖与许可证台账         — 零 langgraph/jiwer/funasr，台账完整
[PASS] 7. 前端 TS/ESLint/单测          — tsc -b --noEmit + eslint --max-warnings=0 + node --test 全通过
[PASS] 8. Alembic 升降级与空库初始化   — 单一 head，upgrade/downgrade/re-upgrade 全通过
[PASS] 9. 后端 pytest 全量回归         — 18 passed, 0 failed（含新增公共契约与安全测试）
```

前端生产构建实测（`cd frontend && npm run build`）：`tsc -b && vite build` 1.15s 构建成功，0 错误。

---

## 6. 后续并行开发与集成顺序

各领域 Agent 基于本基线提交开展独立目录开发，交付后按以下依赖顺序统一集成审核：

1. **公共底座**（本基线已完成：`core/`、`system/`、`projects/`）
2. **执行底座**（`execution/`、`automation/`、`reports/`）
3. **业务模块**（`api_testing/`、`test_management/`、`defects/`、`data_factory/`、`mocking/`、`web_testing/`、`security_testing/`，并按过渡清单完成超长服务拆分）
4. **RAG 知识库**（`knowledge/`）
5. **Agent 工作台**（`agents/`、`skills/`）
6. **前端统一工程**（`frontend/src/`）
