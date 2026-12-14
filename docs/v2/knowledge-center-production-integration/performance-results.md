# Knowledge Center V2 生产集成 — 性能基准与开销分析

> **测试实现 SHA**：`20029b3fb5e52cfad73bd202ef2fb089b6bd7212`（基准采集于合流代码，与最终 SHA 在阅读/预览路径零差异）  
> **执行环境**：macOS 本地独立测试库 `testplatform_v2_kc_int`（PostgreSQL 16 Docker `atp-v2-postgres` + Redis 7 `atp-v2-redis`），无外部真实付费模型调用（`llm_calls = 0`）。

## 1. 305 文档 / 2,141 章节基准对比（冷/热耗时、SQL 次数、Payload 与内存）

执行命令：
```sh
TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_kc_int" \
backend/.venv/bin/python backend/scripts/benchmark_knowledge_center.py
```

样本量：每端点 1 次冷请求 + 10 次热请求（`WARM_ITERATIONS = 10`）；种子数据 305 篇文档、2,141 个章节（`seed_ms = 1793.37 ms`）。

| 端点 | V2 报告热 p95 基线 | 本次冷耗时 | 本次热 p50 | 本次热 p95 | 目标阈值 | SQL 次数 (热均) | Payload (Bytes) | LLM 调用 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `GET /overview` | 31.35 ms | 885.33 ms | 31.01 ms | **34.43 ms** | <= 1,000 ms | 11.0 | 4,191 | 0 |
| `GET /catalog` | 17.48 ms | 19.99 ms | 17.61 ms | **53.56 ms** | <= 500 ms | 9.0 | 12,465 | 0 |
| `GET /documents/{id}/sections` | 19.11 ms | 48.29 ms | 24.12 ms | **35.16 ms** | <= 500 ms | 11.0 | 10,892 | 0 |
| `GET /documents/{id}/content` | 12.32 ms | 16.22 ms | 15.12 ms | **94.02 ms** | <= 500 ms | 7.0 | 704 | 0 |
| `GET /evidence/resolve` | 15.33 ms | 24.71 ms | 21.46 ms | **34.00 ms** | <= 500 ms | 8.0 | 919 | 0 |
| `POST /summary-jobs/preview` | 55.91 ms | 111.76 ms | 58.18 ms | **88.97 ms** | <= 500 ms | 31.0 | 1,637 | 0 |

- **峰值常驻内存（Peak RSS）**：`393.53 MB`（对比 V2 本地报告 `387.62 MB`，增量 +5.91 MB / +1.5%，无内存膨胀）。
- **变动解释**：`POST /summary-jobs/preview` 热 p95 从 55.91 ms 增至 88.97 ms（p50 58.18 ms），原因是 IC02 现在在预览阶段真实枚举全部 305 篇授权文档轻量元数据并计算完整 `manifest_digest` 与预算计划（原基线未持久化完整 `all_members`），仍远低于 500 ms 预算且保持 0 LLM 调用。

## 2. 生产路径续跑、检查点与预算预留实测开销（Mock 确定性适配器）

以下数据采自真实 PostgreSQL + 真实 Worker 生产路径集成测试（`test_integration_continuation_lifecycle.py` 与 `test_integration_budget_scope.py`，使用确定性计数适配器，**非真实外部模型网络耗时**）：

- **45 篇文档全量续跑（cap=20，3 批）**：经真实 `POST /summary-jobs` + 两次 `POST /summary-jobs/{id}/continue`，准确覆盖 `20/45 → 40/45 → 45/45`，每篇文档恰好调用 1 次模型（零重复调用），聚合分母始终保持 45。
- **305 篇文档全量续跑（cap=20，16 批）**：在 IT08 中经 16 批确定性遍历全部 305 篇文档，每篇文档 ID 恰好进入处理集合 1 次；单批 Worker 仅加载当前批 <= 20 篇文档章节正文，不把全部 305 篇原文常驻单次 Worker 内存。
- **预算持久化与分片检查点开销**：每次出站前后执行短事务 `SELECT Job FOR UPDATE` 更新 `Job.usage_json` 与 `Job.result_summary["checkpoints"]`，不跨 Provider HTTP 请求持锁；长文档 65k+ 字符分片在 IT14/IT17 中稳定通过。

## 3. 已知限制与待 Staging 实测项
- 上述本地基准为单机 Docker 环境与确定性 Mock 适配器结果，不代表生产主机 SLA。
- 真实外部 Chat Provider 延迟/费用、真实 2,000+ 用例流水线 + SuperAgent + 索引 + 摘要混合并发负载及目标主机 CPU/RAM/DB 连接池容量选型，统一归入 IT28（`server-acceptance.md` S04 / S09）在授权 Staging 主机执行。
