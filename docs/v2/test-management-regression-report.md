# 测试管理与业务场景体系重构：验收与回归测试报告

## 1. 验收环境与执行命令

- **分支与工作树**：`refactor/test-management`（基于 `rebuild/v2` `229d859` 创建独立 Worktree `/Users/a1/Desktop/ai-test-project-test-management`）
- **数据库**：独立 PostgreSQL 16 测试库 `testplatform_v2_tm_test`（不触碰旧库及主工作区测试库）
- **Alembic 迁移验证命令**：
  ```sh
  alembic upgrade head && alembic downgrade -1 && alembic upgrade head
  ```
  结果：正向升级（`0003_p4_p5_ai -> 0004_test_mgmt_domain`）、反向回滚与重新升级均零报错。
- **回归测试命令**：
  ```sh
  docker run --rm --entrypoint pytest --network ai-test-project_default \
    -v /Users/a1/Desktop/ai-test-project-test-management:/repo -w /repo/backend \
    -e TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@atp-v2-postgres:5432/testplatform_v2_tm_test" \
    ai-test-project-backend \
    tests/test_06_test_management_and_scenarios.py \
    tests/test_01_foundation_and_auth.py \
    tests/test_02_rbac_and_isolation.py \
    tests/test_04_p4_p5_agents_and_ai_eval.py \
    tests/test_05_p6_p7_governance_and_security.py -v
  ```
- **实测结果**：**`17 passed in 24.71s`**（0 failed, 0 skipped）。

## 2. 核心验收项实测覆盖清单

| 验收维度 | 测试用例 / 实测场景 | 结果 |
| --- | --- | --- |
| 需求导入、范围树、策略、测试点与覆盖率 | `test_full_test_asset_lifecycle_generation_review_and_coverage`：批量导入需求（含重复编号跳过）、两级范围树与循环引用拦截、策略创建、覆盖率矩阵（100% 测试点覆盖） | PASS |
| 用例生成与人工审核闭环 | 同上：测试点/用例生成批次 → 未审核拒绝入库 → 批量接受/修改/拒绝 → 重复识别（相似度 ≥ 0.85）→ 正式入库（防重复提交、绝不覆盖既有正式用例）→ 知识库引用追踪 | PASS |
| 可编排库存业务场景 | `test_inventory_business_scenario_and_plan_rerun_failed`：真实本地库存 HTTP 靶机串联「数据准备 → 创建商品 → 入库100 → 条件分支出库30（另一超阈值分支跳过）→ 查询库存70 → 全局业务断言 → 数据清理」 | PASS |
| 场景失败停止、清理保障、版本快照与幂等 | 同上：超额出库触发失败时 `stop_on_failure=True` 阻断后续主步骤，但 `teardown_steps` 依然清理测试商品；更新场景递增版本号与快照；同 `idempotency_key` 返回同一 `TestRun` | PASS |
| 测试套件与计划、历史运行、重跑失败用例 | 同上：计划关联套件执行（1 通过 1 失败）→ 修复断言后调用 `/runs/{run_id}/rerun-failed` 仅重跑失败用例并通过，`summary_json.rerun_of_run_id` 准确关联 | PASS |
| 版本一致性、复制、批量操作与统一回收站恢复 | `test_version_consistency_batch_ops_recycle_bin_and_multi_format_import_export`：用例 v1→v2→回滚 v1 生成 v3、克隆、批量更新、批量软删除、回收站查询与恢复 | PASS |
| CSV / Excel / XMind 导入预览、字段映射、异常与部分成功 | 同上：自定义表头 `field_mapping` + 非法优先级行 + 重复标题行；`partial_success=false` 400 整体拦截；`partial_success=true` 部分成功并自动创建二级套件树；三格式导出及 XMind 回环预览 | PASS |
| 项目隔离与 RBAC 权限 | `test_project_isolation_and_rbac_permissions`：跨项目访问全部被拒；`viewer` 只读禁写；`tester` 不可执行回收站物理清理 `purge`；`owner` 可执行 `purge` | PASS |
| 跨模块兼容与治理红线 | `test_01`/`test_02`/`test_04`/`test_05` 全通过：物理表与 ORM 表 100% 一致（60 张，在 40～60 预算内）、零 LangGraph 依赖、未修改其他 Agent 模块 | PASS |

## 3. 未通过 / 未验证说明

- `tests/test_03_p2_p3_e2e_workflows.py` 中 Web UI Playwright 用例在当前容器镜像缺少系统共享库 `libatomic.so.1`（与本次测试管理重构无关，属于容器基础镜像环境缺依赖），本次未修改 `web_testing` 或容器镜像。
- 未开发 AI 评测、未引入 LangGraph、未接入外部 CI（严格遵守任务边界）。
