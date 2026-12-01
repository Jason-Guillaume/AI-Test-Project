# AI-Test-Project V2 数据库治理与迁移验证报告

## 1. 核心治理指标（PostgreSQL `information_schema` 实测）

| 治理维度 | 旧系统 (`f1cc22d`) | V2 (`rebuild/v2`) | 治理效果 |
| --- | --- | --- | --- |
| ORM 模型定义数 | 302 | **53** | 缩减 82.5% |
| 真实物理业务表数 | 210 (`testplatform_dev`) | **53** (`testplatform_v2`) | 缩减 74.8%，严格落在 40～60 预算内 |
| ORM 与物理表一致性 | 不一致（差 92 张幽灵/遗留表） | **100% 精确一致** | 自动化测试 `test_database_governance_physical_vs_orm_exact_match` 强制校验 |
| Alembic 迁移脚本数 | 114（含大量冲突与历史补丁） | **3**（Baseline + P2-P3 + P4-P5） | 缩减 97.4%，支持从空库一键 `alembic upgrade head` |
| 外键约束数 | 局部缺失 | **124** | 强引用完整性保护 |
| 索引数（含主键/唯一索引） | 冗余与缺失并存 | **187** | 覆盖租户隔离键、外键与高频查询字段 |

## 2. 迁移链与模块表分布

1. `0001_v2_baseline.py`（11 张表）：用户、会话/Token 吊销、API Token、组织、项目、环境、凭据、组织/项目成员、审计日志、系统配置。
2. `0002_p2_p3_testing_p2_p3_测试业务与自动化核心表.py`（+30 张 → 41 张）：统一执行任务/结果、接口集合/定义/用例、测试用例/版本/评审/套件/计划/业务场景、缺陷/分享/回写、报告、数据工厂模板、Web UI 用例、Mock 规则、CI 流水线/运行/Git 仓库、安全扫描任务与发现。
3. `0003_p4_p5_ai_p4_p5_agent_知识库与_ai_评测表.py`（+12 张 → 53 张）：LLM 供应商/模型、Agent 配置/会话/消息/审批、MCP 服务、知识库/文档/分片、AI 评测集/评测运行。

## 3. 事务回滚、并发与备份恢复实测

### 3.1 自动化治理测试（`test_05_p6_p7_governance_and_security.py`）
- **物理表 vs ORM 强一致**：验证 `information_schema.tables` 与 `Base.metadata.tables` 集合差为空，且表数严格处于 `40 <= count <= 60`（实测 53）。
- **事务回滚测试**：模拟写入中段抛出异常触发 `session.rollback()`，验证脏数据未落库。
- **并发写入测试**：4 线程并发创建项目，验证唯一键与事务隔离正常，无死锁、无数据串写。
- **任务幂等与非幂等防重试**：验证相同 `idempotency_key` 命中已有任务不重复入队；非幂等任务强制 `max_retries=0`。

### 3.2 PostgreSQL 真实备份与恢复演练
已在隔离的 `atp-v2-postgres` 容器执行完整演练：
1. `pg_dump -U atp_v2 -d testplatform_v2 > /tmp/v2_backup_verify.sql` 导出成功。
2. 新建临时库 `testplatform_v2_restore_check` 并通过 `psql` 全量导入。
3. 查询恢复库 `information_schema.tables` 验证 **53 张业务表 100% 完整恢复**，随后清理临时库与临时文件。

## 4. 旧库到 V2 独立 ETL 迁移工具

提供独立脚本 [etl_legacy_to_v2.py](file:///Users/a1/Desktop/ai-test-project/backend/scripts/etl_legacy_to_v2.py)，严禁直接修改旧库 `testplatform_dev`：
- 支持 `--dry-run` 预检、字段与外键映射、幂等去重、SHA-256 数据核对与单事务失败回滚。
- 因旧库历史数据结构存在大量废弃表，当前仅迁移核心组织/项目/用户/测试资产映射，生产正式割接前需在目标环境先跑 `--dry-run` 对账。
