# 数据库迁移与回滚验证报告（G6）

- **迁移文件**：`backend/alembic/versions/harden_execution_security_and_revisions.py`
- **修订链**：`down_revision = "add_execution_integrity"` → `revision = "harden_execution_security"`（单 HEAD，未修改任何已发布历史迁移）
- **验证数据库**：本地隔离测试库 `testplatform_v2_test`（`127.0.0.1:5433`）

## 1. 变更清单（单次最小可逆迁移）

1. **既有表增量字段与索引**：
   - `jobs`：新增 `claim_token VARCHAR(64)`。
   - `test_runs`：新增 `intent_digest VARCHAR(64)`、`current_report_id INTEGER REFERENCES reports(id)`、`amended_at TIMESTAMPTZ`；并在迁移内自动回填历史 `case_run` 行的 `current_report_id`。
   - `reports`：新增 `revision_no INTEGER NOT NULL DEFAULT 1`、`is_current BOOLEAN NOT NULL DEFAULT true`、`supersedes_report_id INTEGER REFERENCES reports(id)`、`publication_status VARCHAR(24) NOT NULL DEFAULT 'published'`、`amendment_reason TEXT NOT NULL DEFAULT ''`、`amended_at TIMESTAMPTZ`、`snapshot_json JSONB NOT NULL DEFAULT '{}'`；以 `uq_reports_case_run_current` 与 `uq_reports_run_revision` 替换旧单报告约束 `uq_reports_case_run_active`。
2. **新增 3 张核心治理表（物理表总数 96 → 99，与 ORM `Base.metadata` 100% 匹配）**：
   - `execution_snapshots`：受限加密执行快照密文、密钥版本 `key_id`、凭据引用元数据、撤销时间戳与权限索引；
   - `execution_operation_claims`：Worker 操作所有权令牌、尝试号、操作状态机与对账标记；
   - `test_case_evidence_reviews`：显式授权版本化证据复核记录。

## 2. 隔离库实测矩阵结果

| 场景 | 执行路径 | 实测结果 | 关键核验证据 |
|---|---|---|---|
| **S1. 空库全新初始化** | `DROP SCHEMA public CASCADE` → `alembic upgrade head` | **PASS** | `alembic current = harden_execution_security (head)`，物理表 `99` 张，ORM 校验 100% 一致。 |
| **S2. 带历史数据升级（`add_execution_integrity` → `head`）** | 升级至 `add_execution_integrity` → 灌入 9 张关联表历史记录（含旧版 `manifest-v1` 明文与手工运行报告）→ 采集升级前 SHA-256 → `alembic upgrade head` → 复核升级后 SHA-256 | **PASS** | 9 张表全部行数与 SHA-256 **100% 完全一致（零数据丢失）**；`test_runs.current_report_id` 精确回填（run #1→report #1，run #2→report #2）；历史报告默认 `revision_no=1, is_current=true, publication_status='published'`。 |
| **S3. 历史明文遗留干跑盘点** | 升级后执行 `inventory_legacy_manifests(project_id=1)` | **PASS** | `dry_run=true`，准确识别 `legacy_manifest_v1_run_ids=[1, 2]`、`suspected_unredacted_run_ids=[1]`、`suspected_unredacted_job_ids=[1]`，输出中**零明文凭据回显**且未修改任何历史行。 |
| **S4. 单修订状态降级与二次升级往返** | `alembic downgrade add_execution_integrity` → 复核 SHA-256 → `alembic upgrade head` → 复核 SHA-256 | **PASS** | 升降级往返零报错，9 张历史表 SHA-256 与升级前完全一致，`current_report_id` 回填幂等。 |
| **S5. 多修订报告存在时的降级保护守卫** | 为 run #2 写入修订 v2 报告（v1 `is_current=false` + v2 `is_current=true`）→ 尝试 `alembic downgrade add_execution_integrity` | **PASS（闭环拒放）** | 数据库在重建旧唯一索引 `uq_reports_case_run_active` 时触发 `UniqueViolation` 明确中止，**防止静默覆盖或删除历史不可变报告修订**。 |

### S2 升级前后表数据 SHA-256 校验记录

| 表名 | 行数 | 升级前 / 升级后 / 降级后再升级 SHA-256（完全一致） |
|---|---:|---|
| `users` | 1 | `219fe370ef5f5515b01ff3065f7b91ea8b2a891ad5f6f31422fd0556ce47f28c` |
| `projects` | 1 | `428ee794b78d35dbb558f2e3ffb822fc4d1d4f42311786640196b4b4963c8e2e` |
| `environments` | 1 | `d126a6286b6fd033933d2a110ee2ae8f6c5ae87e366ae33658eed6a0135dc9ff` |
| `test_cases` | 2 | `cdcb675012c7819d62412a13f7bf09f4626e44d6987dec8306af2e60b362af1b` |
| `test_case_execution_links` | 1 | `95139d80a11d40c96b37205c0403ba3c98dd58cd08fd147a43fed0918848fc7d` |
| `jobs` | 1 | `3e66c164d2d1b154285997e7615c90f6aaa8b407a1581f150eb4770203ac9b85` |
| `test_runs` | 2 | `7eeaee089e572298b06cabe2dc6424b1e04044beebd46e336817908a428cf954` |
| `test_results` | 2 | `d25b1c45adb3ae447b734718239cd980195dee2c255f556650ea8daf1cd98042` |
| `reports` | 2 | `0559583c6722a50bde16737241818920a1a2c3a378f0cbb4e1178356efc4e1ee` |

## 3. 生产/验收环境迁移与回滚操作约束

1. **升级前必做**：
   - 执行全库逻辑备份（`pg_dump -Fc`）并核对校验和；
   - 在数据库之外的安全配置中心/环境变量中配置 `ENCRYPTION_KEY`（合法 Fernet 密钥）与 `ENCRYPTION_KEY_ID`（严禁将密钥写入数据库或仓库）；
   - 核查 `alembic current` 处于 `add_execution_integrity`。
2. **回滚风险与决策准则**：
   - 若升级后尚未产生多修订报告、加密执行快照与显式复核记录，可直接 `alembic downgrade add_execution_integrity` 零损回退；
   - 若升级后已产生业务数据：降级会删除 `execution_snapshots`、`execution_operation_claims`、`test_case_evidence_reviews` 三张新表及多修订列；且若同一 `run_id` 已存在多份未软删 `case_run` 报告修订，`downgrade` 会触发唯一索引保护中止。此时**严禁直接删除历史修订**，应优先通过升级前备份恢复或先由架构负责人导出归档多修订快照后再决定是否回退。
