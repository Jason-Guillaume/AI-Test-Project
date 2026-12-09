# F0 — Alembic 迁移阻塞修复与验证报告（Migration Verification）

## 1. 阻塞根因与环境排查

- 涉事迁移文件：`backend/alembic/versions/create_web_ui_assets_and_data_bindings.py`
- 原 `revision`：`create_web_ui_assets_and_data_bindings`（长度 **38 字符**）
- 失败原因：PostgreSQL 标准 `alembic_version.version_num` 列定义为 `VARCHAR(32)`，执行 `alembic upgrade head` 时触发 `StringDataRightTruncation`。
- 环境核查结果：
  - 核查本地 `atp-v2-postgres`（PostgreSQL 16 + pgvector，端口 5433）下全部数据库 `alembic_version` 表均为 `character varying(32)`；
  - `create_web_ui_assets_and_data_bindings` 处于迁移链末端叶子节点，无任何下游迁移依赖，且因长度超限从未在任何真实 PostgreSQL 环境成功应用。

## 2. 修复方案与永久门禁

1. **缩短版本号**：将 `revision` 调整为 `add_web_assets_and_bindings`（长度 **27 字符**，全局唯一），严格保留 `down_revision = "harden_execution_security"` 与表结构定义不变。
2. **新增静态门禁**：在 `scripts/gate_checks.py` 新增 `validate_alembic_revisions(versions_dir, max_length=32)` 并接入 `scripts/quality_gate.py`（含 `--fast` 模式），自动拦截：
   - `revision` 超过 32 字符；
   - `revision` 重复或为空；
   - `down_revision` 悬空引用；
   - 多 head 分支。
3. **新增专项回归测试**：`backend/tests/test_alembic_revisions_and_upgrade.py`。

## 3. 真实 PostgreSQL `VARCHAR(32)` 实测结果

测试命令：`backend/.venv/bin/python -m pytest backend/tests/test_alembic_revisions_and_upgrade.py -v`

| 用例 | 验证内容 | 结果 |
| --- | --- | --- |
| `test_alembic_revisions_length_and_uniqueness` | 全仓所有迁移文件 `len(revision) <= 32`、唯一、无悬空依赖、单一 head | PASS |
| `test_alembic_revisions_rejects_overlong_and_duplicate` | 校验器对 38 字符超长与重复 revision 准确报错拦截 | PASS |
| `test_postgres_varchar32_historical_upgrade_downgrade_and_reupgrade` | 真实 PostgreSQL `VARCHAR(32)` 版本表：① 升级至历史基线 `harden_execution_security` 校验列长=32 → ② 升级至 `head` (`add_web_assets_and_bindings`) 校验 `web_ui_assets` / `data_asset_bindings` 建表 → ③ `downgrade -1` 校验清表 → ④ `upgrade head` 再次建表 → ⑤ 空库初始化 `upgrade head` | PASS（3 passed in 19.49s） |

- 未使用任何手动修改 `alembic_version` 或 `alembic stamp` 绕过手段。
