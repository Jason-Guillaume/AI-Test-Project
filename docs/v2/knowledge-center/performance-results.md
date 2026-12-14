# Knowledge Center 性能基准测试报告（Performance Results）

> **分支**：`feature/knowledge-center`（基线 `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）  
> **基准脚本**：`backend/scripts/benchmark_knowledge_center.py`  
> **测试环境**：本地隔离 PostgreSQL 16（pgvector）测试库，单机 macOS（Python 3.14 + FastAPI TestClient），无外部 LLM 调用。

## 1. 夹具规模与测量条件

| 指标 | 实测值 |
|---|---|
| 夹具文档数 | **305 篇**（含中英混合长文档、重复标题文档、无标题纯文本文档） |
| 活跃章节投影数 | **2,141 条** |
| 夹具初始化耗时（`seed_ms`） | `1,204.38 ms` |
| 热态重复次数（`warm_iterations`） | `10` |
| 浏览与预览期间外部 LLM 调用次数 | **`0`**（零被动调用） |
| 进程峰值 RSS（`peak_rss_mb`） | `394.37 MB` |

## 2. 接口延迟、SQL 次数与响应体大小（同夹具实测）

| 端点 | 冷启动 (ms) | Warm p50 (ms) | Warm p95 (ms) | Warm Max (ms) | SQL 次数 | Payload (Bytes) | 目标阈值 | 判定 |
|---|---:|---:|---:|---:|---:|---:|---|---|
| `GET /overview` | `852.47` | `31.21` | **`34.27`** | `34.27` | `11` | `4,191` | warm p95 <= 1,000 ms | **PASS** |
| `GET /catalog` (page_size=20) | `19.85` | `17.80` | **`25.41`** | `25.41` | `9` | `12,465` | warm p95 <= 500 ms | **PASS** |
| `GET /documents/{id}/sections` | `24.55` | `18.27` | **`22.90`** | `22.90` | `11` | `11,006` | warm p95 <= 500 ms | **PASS** |
| `GET /documents/{id}/content` | `13.65` | `13.49` | **`15.55`** | `15.55` | `7` | `709` | warm p95 <= 500 ms | **PASS** |
| `GET /evidence/resolve` | `13.78` | `13.55` | **`14.28`** | `14.28` | `7` | `924` | warm p95 <= 500 ms | **PASS** |
| `POST /summary-jobs/preview`（25 篇截断 <= 20） | `60.21` | `44.48` | **`47.02`** | `47.02` | `28` | `545` | 有界批量 <= 20 & 0 LLM | **PASS** |

## 3. 资源与隔离结论

- **有界查询与防 N+1**：305 篇文档下 `/catalog` 仅执行 `9` 条 SQL、Payload `12.5 KB`，不返回全文与向量；`/content` 强制 `64 KB` 字节上限截断。
- **后台队列隔离**：`knowledge_summary` 与 `knowledge_projection` 路由至 `atp_background`（`backend/app/modules/execution/rq_routes.py`），每项目默认并发 key `ksum:{project_id}` 限流为 1，不抢占 `atp_agent` 与 `atp_pipeline` 通道。
- **真实模型吞吐/成本基准**：本地未调用外部付费 LLM（遵守零未授权外发红线），真实模型延迟与 Token 计费留待独立授权的 `server-acceptance.md` 阶段测量（状态：`NOT RUN`）。
