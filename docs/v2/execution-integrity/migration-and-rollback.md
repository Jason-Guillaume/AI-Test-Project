# AI-Test V2 数据库迁移、回滚与运维手册（C0–C7）

- **新增迁移文件**：`backend/alembic/versions/add_execution_integrity_and_traceability.py`
- **Revision**：`add_execution_integrity`
- **Down Revision**：`add_business_workflow_closure`
- **迁移特征**：单一 head、增量可逆、零表删除、保留全部历史测试计划/运行/结果/报告数据；严禁改动已发布历史迁移链。

---

## 1. Schema 变更清单

### 1.1 新增列（8 列，均带安全默认值或可空）
| 表名 | 列名 | 类型 / 默认值 | 用途 |
|---|---|---|---|
| `test_case_execution_links` | `is_required` | `BOOLEAN NOT NULL DEFAULT false` | C0 必选/替代聚合裁决策略 |
| `test_case_execution_links` | `version` | `INTEGER NOT NULL DEFAULT 1` | 绑定版本号（防止修改绑定篡改历史证据语义） |
| `test_runs` | `version` | `INTEGER NOT NULL DEFAULT 1` | C2 乐观锁与原子完结版本计数 |
| `test_results` | `version` | `INTEGER NOT NULL DEFAULT 1` | C2 手工结果并发保存 `expected_version` 冲突防护 |
| `automation_tests` | `source_repo_id` | `INTEGER NULL`（FK `git_repositories.id ON DELETE SET NULL`） | C5 稳定仓库身份外键索引 |
| `automation_tests` | `source_local_project_id` | `INTEGER NULL`（FK `local_projects.id ON DELETE SET NULL`） | C5 稳定本地项目身份外键索引 |
| `automation_ingestions` | `amendment_no` | `INTEGER NOT NULL DEFAULT 0` | C5 同运行标识载荷修订批次号 |
| `automation_ingestions` | `reconciliation_json` | `JSONB NOT NULL DEFAULT '{}'` | C4/C5 双流对账诊断摘要持久化 |

### 1.2 约束与唯一索引（3 项）
1. `uq_reports_case_run_active`（部分唯一索引）：`ON reports (run_id) WHERE deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run'` —— 保证并发完结同一 `case_run` 仅生成唯一 1 份活跃报告，同时不影响手工为运行创建的普通报告。
2. `uq_automation_test_identity_v2`：`UNIQUE (project_id, source_key, framework, canonical_key, parameter_key)` —— 替代旧 `(project_id, source_key, canonical_key, parameter_key)`，引入 `framework` 避免跨框架同名碰撞。
3. `uq_automation_ingestion_run_scope`：`UNIQUE (project_id, source_key, run_identity, amendment_no)` —— 支持幂等重放与显式 `allow_amendment` 修订批次共存。

---

## 2. 本地隔离 PostgreSQL 迁移矩阵验证结果

全部验证在独立隔离测试库 `testplatform_v2_test`（`127.0.0.1:5433`）执行，未触碰任何开发/生产库：

| 验证路径 | 起点修订 | 终点修订 | 结果 | 关键实证 |
|---|---|---|---|---|
| 1. 空库初始化 | 空 schema | `add_execution_integrity` | **PASS** | 单一 head `add_execution_integrity (head)`；8 个新增列、3 个新增唯一索引/约束全部就位 |
| 2. 已审阅 B0 Head 含数据升级 | `add_business_workflow_closure` | `add_execution_integrity` | **PASS** | 预埋 6 张核心历史表（`test_plans`、`test_runs`、`test_results`、`automation_tests`、`test_case_execution_links`、`reports`），升级前后行数与 SHA-256 100% 匹配；默认值 `(is_required=false, link.version=1, run.version=1, result.version=1, amendment_no=0)` 精确生效 |
| 3. 降级与二次升级往返 | `add_execution_integrity` | `downgrade -1` → `upgrade head` | **PASS** | 回退至 `add_business_workflow_closure` 清理新增列/约束并恢复旧约束，再升回 `add_execution_integrity` 成功 |
| 4. Pre-B0 历史库跨越升级 | `add_rag_ecosystem_cols` | `add_execution_integrity` | **PASS** | 预埋早期 `test_cases`（SHA-256 `0e9c2bcb...`）连续跨越 B0 与 C0 迁移链零丢失 |

### B0 Head 升级前后 SHA-256 核对记录
- `test_plans` (1 行)：`e8596eea9cf6fe4375593d7da6ffd9cd41a0e1d6ddb737bdd8858cd394de5406`（前后一致）
- `test_runs` (2 行)：`b9a78a8124aa40527baca72e903ce92f1d949128ed66532d9fc6796c15262af7`（前后一致）
- `test_results` (2 行)：`a24917f6ef25fa8b5d6c0a2c15e832699d81c9e467e1798511be7a8a5c13db61`（前后一致）
- `automation_tests` (1 行)：`457c1d6cafefcc976cd00523c162acb821dabb6a1ff57bfccc8606f8d82ab811`（前后一致）
- `test_case_execution_links` (1 行)：`c853fde6bd74053452d1f945234a68abbceac84f19bb058cdc7b900b07721249`（前后一致）
- `reports` (1 行)：`462d98cfb4e83438218f517f95e9e67f978e24a9f188c28110ba09887cc270ea`（前后一致）

---

## 3. 生产/测试服务器升级与回滚 Runbook

### 3.1 升级前强制检查
1. **逻辑备份**：执行 `pg_dump -Fc -d <db> -f backup_pre_execution_integrity_$(date +%Y%m%d_%H%M%S).dump`。
2. **唯一键前置排查**（防止线上历史脏数据导致建索引失败）：
   ```sql
   -- 1) 检查是否存在同一 case_run 多份未删除的 case_run 类型报告
   SELECT run_id, COUNT(*) FROM reports
   WHERE deleted_at IS NULL AND run_id IS NOT NULL AND report_type = 'case_run'
   GROUP BY run_id HAVING COUNT(*) > 1;

   -- 2) 检查是否存在 (project_id, source_key, framework, canonical_key, parameter_key) 重复行
   SELECT project_id, source_key, framework, canonical_key, parameter_key, COUNT(*)
   FROM automation_tests
   GROUP BY 1, 2, 3, 4, 5 HAVING COUNT(*) > 1;
   ```
3. **执行迁移**：停止写入 Worker → 运行 `alembic upgrade head` → 校验 `alembic current` 为 `add_execution_integrity (head)` → 启动新版本后端与前端。
4. **遗留资产归并（可选运维动作）**：升级完成后在各项目调用 `POST /automation-tests/reconcile-legacy?dry_run=true` 审核提案，确认无误再执行 `dry_run=false`。

### 3.2 回滚说明与风险提示
> [!WARNING]
> 执行 `alembic downgrade add_business_workflow_closure` 属于**破坏性降级**：会删除上述 8 个新增列与 3 个新索引/约束。若升级后已产生修订批次（`amendment_no > 0`）或新配置的 `is_required=true` 策略，直接降级将丢失这些新增元数据，且若存在多条同 `(project_id, source_key, run_identity)` 的修订台账，降级前需先导出并归档 `amendment_no > 0` 记录，或优先通过升级前 `pg_dump` 快照整库恢复。
