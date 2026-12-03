# Allure 报告静态交付基线测量报告（P0）

> **测量基线提交**：`feature/v2-superagent-release-hardening @ 6cf244feba8cb35f60d5f35c7d50d96844a2b06d`  
> **测量环境**：macOS（Intel Core i5-10600, 12 逻辑核, 64 GB RAM），Docker Desktop 容器桥接回环网络（`127.0.0.1:5180` → `atp-v2-frontend` Nginx 1.31.9 → `atp-v2-backend` FastAPI/Uvicorn → PostgreSQL 16 + Redis 7.4）；Allure CLI 固定版本 `2.32.2`；Playwright Chromium `1.64.0`。  
> **测量边界声明**：本报告全部数值均来自本地同机容器栈与真实不可变 Allure 2 报告包；**真实生产服务器域名、公网 TLS/HTTP/2、办公网/飞书内嵌浏览器耗时处于 `SERVER ACCEPTANCE PENDING` 状态**，须由项目负责人在受控环境执行 S01 补采。

---

## 1. 不可变基准测试夹具清单（A/B/C 同包复测）

所有夹具均通过真实 `pytest` + `allure-pytest` 执行受控用例集（包含 `passed`、`failed`、`broken`、`skipped`、同 `historyId` 重试记录、2 轮真实 `history/` 趋势与代表性 JSON / ~136 KB 诊断日志附件），再由容器内固定版本 `allure 2.32.2 generate` 生成，完整清单见 [fixture_manifest.json](metrics/fixture_manifest.json)。

| 夹具名称 | 最终用例数（通过/失败/损坏/跳过） | 资产文件数 | 解压总字节 | ZIP 字节 | ZIP SHA-256（前 16 位） | 目录内容 SHA-256（前 16 位） | 最大 3 个文件 |
| --- | --- | ---: | ---: | ---: | --- | --- | --- |
| `allure_300` | 300（240 / 24 / 12 / 24 + 15 重试） | 420 | 4,236,744 B（4.04 MB） | 1,413,541 B | `9c45c7b3521c6a35` | `3cb6dff58a7a6216` | `styles.css` (1.60 MB), `app.js` (792 KB), `data/attachments/*.txt` (136 KB) |
| `allure_2000` | 2,000（1680 / 120 / 60 / 140 + 40 重试） | 2,378 | 13,075,120 B（12.47 MB） | 3,591,683 B | `ba73243b05316e96` | `22a266c12d0573f8` | `styles.css` (1.60 MB), `app.js` (792 KB), `history/history.json` (757 KB) |

---

## 2. 未改动基线（P0）核心实测结果

原始样本 CSV/JSON 与脱敏瀑布流见 [baseline_samples.csv](metrics/baseline_samples.csv)、[baseline_summary.json](metrics/baseline_summary.json) 与 [baseline_waterfall_redacted.json](metrics/baseline_waterfall_redacted.json)。

### 2.1 顺序访问与 `curl` 诊断（每夹具各 20 次独立冷/热缓存采样）

| 指标 | `allure_300`（基线 P0） | `allure_2000`（基线 P0） | 观测与诊断 |
| --- | ---: | ---: | --- |
| 单公开资产 SQL 查询数 | **3 次 / 资产** | **3 次 / 资产** | 首屏 14 个请求合计触发 **42 次 SQL**（版本 + 分享 + 报告逐次查询） |
| 入口 `index.html` TTFB（p50 / p95） | 9.4 ms / 18.8 ms | 10.4 ms / 30.1 ms | 本地单并发延迟低，但高并发迅速劣化 |
| 冷缓存首屏可用概览（p50 / p95） | 427.7 ms / 519.0 ms | 424.4 ms / 465.6 ms | 确定性选择器 `.summary-widget__stats` + 总数文本可见 |
| 冷缓存首屏传输量 / Gzip 命中数 | **2,412,743 B（2.30 MB）/ 0** | **2,412,764 B（2.30 MB）/ 0** | `Content-Encoding: identity`，零压缩 |
| 热缓存重复导航概览（p50 / p95） | 132.4 ms / 315.1 ms | 121.0 ms / 133.7 ms | 无 `Cache-Control` 与 `304` 协商，热加载仍全量重传 2.30 MB |
| 失败用例详情展开（p50 / p95） | 98.9 ms / 140.8 ms | 116.6 ms / 118.3 ms | 2,000 用例 `data/suites.json` 未压缩达 **692.8 KB** |
| 代表性附件展开（p50 / p95） | 102.4 ms / 162.0 ms | 44.1 ms / 108.1 ms | 136 KB 日志附件完全未压缩 |

### 2.2 并发浏览压力测试（10 与 20 并发真实 Chromium 观众）

| 并发观众数 | `allure_300` 成功率与概览耗时 | `allure_2000` 成功率与概览耗时 | 系统现象 |
| ---: | --- | --- | --- |
| **10 并发** | 10/10 成功，p50 = **3,287.1 ms**，p95 = **3,763.5 ms**（超过 3s 目标） | 10/10 成功，p50 = **4,197.7 ms**，p95 = **4,731.9 ms** | 140 个并发资产请求排队，入口 TTFB p95 飙升至 390–398 ms |
| **20 并发** | **0/20 成功（20/20 全部 30,000 ms 超时！）** | **0/20 成功（20/20 全部 30,000 ms 超时！）** | **发生级联饥饿死锁**：后端日志实测 `/readyz` 被阻塞达 **25,929 ms**，Nginx 大量记录 `499` |

---

## 3. 瓶颈根因归因与决策映射

1. **核心并发瓶颈（触发 P2 + P3）**：
   - `reports/router.py` 的同步端点 `def view_public_allure_static_asset(..., db: Session = Depends(get_db))` 在返回 `FileResponse` 期间持续持有 SQLAlchemy 连接池连接（`pool_size=10, max_overflow=20`，上限 30）。
   - 同时 Starlette `FileResponse` 通过 AnyIO 默认 40 线程池读取大文件（`styles.css` 1.60 MB、`app.js` 792 KB）。当 20 个浏览器并发打开（20 × 6 = 120 并发连接）时，前 30 个请求占满 DB 连接并在 `FileResponse` 中等待线程池读盘，后 40 个请求占满 AnyIO 线程池等待 DB 连接池空位，形成**DB 连接池与 AnyIO 线程池互锁饥饿**，直接导致整机 30 秒无响应（连 `/readyz` 探针同步超时）。
2. **传输体积瓶颈（触发 P1）**：
   - `frontend/nginx.conf` 未启用 Gzip 与上游 Keep-Alive 连接复用；单次首屏零压缩传输 2.30 MB，2,000 用例的 `data/suites.json`（692.8 KB）与大日志附件（136 KB）在公网/移动飞书环境下下载时间会成倍放大。
3. **存储隔离与日志卫生隐患（触发 P2 + P3）**：
   - `docker-compose.v2.yml` 原设置 `STORAGE_ROOT=/data/storage`，而 `storage.py` 仅读取 `ARTIFACT_STORAGE_DIR`，导致容器内实际落盘于非共享层 `/app/data/artifacts` 且所有产物混放，无法安全挂载只读报告卷。
   - 基线实测中，FastAPI `app.main`、Uvicorn `uvicorn.access` 与 Nginx `access.log` 均直接输出明文 `/api/v1/public/reports/<share_token>/...`。

---

## 4. 基线浏览器实景截图

- 300 用例基线概览：[baseline_allure_300_overview.png](screenshots/baseline_allure_300_overview.png)
- 2,000 用例基线概览：[baseline_allure_2000_overview.png](screenshots/baseline_allure_2000_overview.png)
- 2,000 用例失败详情与附件：[baseline_allure_2000_failed_detail.png](screenshots/baseline_allure_2000_failed_detail.png)
