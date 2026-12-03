# Allure 报告性能与 SuperAgent 稳定性本地验收实测报告（P0–P5）

> **工作分支与代码基线**：`feature/v2-allure-perf-agent-stabilization`（代码提交 `0cfa6ba`、`6cad7ca`、`a12a77f`，基于 `feature/v2-superagent-release-hardening @ 6cf244f`）  
> **测试环境**：macOS（Intel Core i5-10600, 12 核, 64 GB RAM），Docker Compose 真实容器栈（Nginx `1.31.9` + FastAPI/Uvicorn + PostgreSQL `16` + Redis `7.4` + RQ Worker + Scheduler），Allure CLI `2.32.2`，Playwright Chromium `1.64.0`。  
> **脱敏声明**：所有指标 CSV/JSON、瀑布流与日志中均已脱敏公开分享 Token 与测试凭据。

---

## 1. 同不可变报告包 A/B/C 性能对比（300 与 2,000 用例）

均采用完全相同的不可变真实 Allure 2.32.2 报告包（`allure_300` SHA-256 `9c45c7b3521c6a35`；`allure_2000` SHA-256 `ba73243b05316e96`），每组各执行 20 次冷缓存顺序采样、20 次热缓存重复导航采样、5 次失败用例详情与附件展开，以及 10 / 20 并发 Chromium 观众压测。完整原始样本见 [baseline_samples.csv](metrics/baseline_samples.csv)、[compression_only_samples.csv](metrics/compression_only_samples.csv) 与 [optimized_samples.csv](metrics/optimized_samples.csv)。

### 1.1 `allure_300`（300 用例 / 420 资产 / 解压 4.04 MB）

| 指标 | 基线（P0） | 仅压缩（P1） | 完整优化（P2+P3） | 改善幅度 / 目标判定 |
| --- | ---: | ---: | ---: | --- |
| 单资产 SQL 查询数（未命中 → 命中缓存） | 3 → 3 | 3 → 3 | **1 → 0** | **-66.7% / -100%**（达成 ≤ 1 SQL 目标） |
| 入口 `index.html` TTFB（p50 / p95） | 9.4 / 18.8 ms | 8.6 / 13.4 ms | **5.8 / 8.7 ms** | **p95 -53.7%**（目标 ≤ 500 ms ✅） |
| 冷缓存可用概览（p50 / p95） | 427.7 / 519.0 ms | 399.3 / 449.3 ms | **305.8 / 370.8 ms** | **p95 -28.6%**（目标 ≤ 3,000 ms ✅） |
| 冷缓存首屏实际传输字节 | 2,412,743 B | ~993 KB（gzip） | **992,506 B** | **-58.9%**（`app.js` -73.1%，`suites.json` -92.0%） |
| 热缓存重复导航概览（p50 / p95） | 132.4 / 315.1 ms | 114.4 / 313.3 ms | **119.6 / 178.6 ms** | **p95 -43.3%**（目标 ≤ 2,000 ms ✅） |
| 热缓存传输字节（`304` 命中数） | 2,412,743 B（0） | 2,412,743 B（0） | **1,845 B（6 × 304）** | **-99.92%**（敏感数据仍 `no-store`） |
| 失败用例详情 / 附件展开（p50 / p95） | 98.9 / 140.8 ms；102.4 / 162.0 ms | 89.9 / 90.9 ms；47.1 / 103.9 ms | **98.3 / 108.0 ms；47.0 / 110.7 ms** | 136 KB 日志附件压缩 **-95.9%** ✅ |
| **10 并发观众**（成功率 / 概览 p50 / p95） | 10/10，3,287 / 3,763 ms | 10/10，2,582 / 3,012 ms | **10/10，1,647 / 1,900 ms** | **p95 -49.5%，0 错误** ✅ |
| **20 并发观众**（成功率 / 概览 p50 / p95） | **0/20（20/20 全部 30s 超时）** | **0/20（20/20 全部 30s 超时）** | **20/20，2,728 / 3,673 ms** | **0% → 100% 成功，0 错误** ✅ |

### 1.2 `allure_2000`（2,000 用例 / 2,378 资产 / 解压 12.47 MB）

| 指标 | 基线（P0） | 仅压缩（P1） | 完整优化（P2+P3） | 改善幅度 / 目标判定 |
| --- | ---: | ---: | ---: | --- |
| 入口 `index.html` TTFB（p50 / p95） | 10.4 / 30.1 ms | 9.2 / 15.2 ms | **6.1 / 9.9 ms** | **p95 -67.1%**（目标 ≤ 500 ms ✅） |
| 冷缓存可用概览（p50 / p95） | 424.4 / 465.6 ms | 418.7 / 564.2 ms | **318.5 / 460.0 ms** | **目标 ≤ 5,000 ms ✅** |
| 冷缓存首屏实际传输字节 | 2,412,764 B | ~993 KB（gzip） | **992,514 B** | **-58.9%**（`data/suites.json` 692.8 KB → **51.7 KB，-92.5%**） |
| 热缓存重复导航概览（p50 / p95） | 121.0 / 133.7 ms | 114.5 / 162.1 ms | **152.5 / 184.4 ms** | **目标 ≤ 2,000 ms ✅**，传输 **1,853 B（-99.92%）** |
| 失败用例详情 / 附件展开（p50 / p95） | 116.6 / 118.3 ms；44.1 / 108.1 ms | 100.7 / 108.6 ms；46.5 / 112.3 ms | **103.9 / 143.3 ms；53.0 / 121.1 ms** | 5/5 附件正常加载 ✅ |
| **10 并发观众**（成功率 / 概览 p50 / p95） | 10/10，4,198 / 4,732 ms | 10/10，2,577 / 3,009 ms | **10/10，2,417 / 2,557 ms** | **p95 -46.0%，0 错误** ✅ |
| **20 并发观众**（成功率 / 概览 p50 / p95） | **0/20（20/20 全部 30s 超时）** | **0/20（20/20 全部 30s 超时）** | **20/20，3,326 / 4,205 ms** | **0% → 100% 成功，0 错误** ✅ |

---

## 2. 真实 Nginx + FastAPI + PG16 + Redis7 安全与回退开关实测

在本地运行态 Compose 栈（`http://127.0.0.1:5180`）分别对**卸载开启模式**与**回退关闭模式**（`V2_ALLURE_STATIC_OFFLOAD_ENABLED=false V2_ALLURE_AUTH_CACHE_ENABLED=false`）执行全套端到端安全核验，**双模式全部 13/13 项通过**：

- 外部直访 `/_internal_allure/...`：Nginx 返回 **`404`**
- Nginx `/srv/allure-readonly` 挂载写探测：确认 **`Read-only file system`**
- `app.js` 压缩与安全头：`Content-Encoding: gzip`、`Vary: Accept-Encoding`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`Content-Security-Policy` 均有效且不泄露 `X-Accel-Redirect`
- 非压缩与回退：PNG 附件无 `Content-Encoding`（不重复压缩）；`Accept-Encoding: identity` 返回明文原文
- 协议能力：大日志附件 `Range: bytes=0-63` 返回 **`206`**（64 B）；`HEAD` 返回 **`200`**（0 B）；缺失文件返回 **`404`**
- 鉴权前置 304：吊销前携带 `If-None-Match` 返回 **`304`**；执行吊销后携带相同 `ETag` 立即返回 **`404`**
- 日志卫生：抽查 `atp-v2-frontend`（Nginx）与 `atp-v2-backend`（FastAPI + Uvicorn）容器日志，**零明文 `share_token` 泄露**

---

## 3. 全量工程质量门禁与自动化回归（10/10 PASS）

### 3.1 `REDIS_URL="redis://127.0.0.1:6380/0" python3 scripts/quality_gate.py`

```text
[PASS] 1. Ruff 静态检查与复杂度
  All checks passed!
[PASS] 2. Import Linter 架构边界
  Contracts: 3 kept, 0 broken.
[PASS] 3. 前后端循环依赖检查
  前后端循环依赖检查通过（后端模块 15 个，前端节点 147 个）
[PASS] 4. 命名、行数、函数长度与豁免校验
  文件命名、物理行数、函数长度与豁免表检查全部通过
[PASS] 5. 语法与失效导入检查
  全仓库 Python 语法与失效导入检查通过
[PASS] 6. 禁止依赖与许可证台账
  禁止依赖、违禁能力与开源许可证台账检查通过
[PASS] 7. 前后端 OpenAPI 契约一致性
  前后端 OpenAPI 契约完全一致
[PASS] 8. 前端 TS/ESLint/单测
  前端 TypeScript、ESLint 与单元测试全部通过
[PASS] 9. Alembic 升降级与空库初始化
  Alembic 单一 head、空库初始化与 upgrade/downgrade/re-upgrade 全通过
[PASS] 10. 后端 pytest 全量回归
  110 passed, 1 warning in 486.36s (0:08:06)

全部 10 项本地工程质量门禁全部通过！
```

新增专项自动化测试覆盖：
- `backend/tests/test_allure_delivery_security_and_cache.py`（4 个综合用例）：单次 SQL 断言、卸载/回退双路径、`.gz` 伴生文件、HEAD/Range、越权/错版本/软删/过期/清理/编码穿越/符号链接逃逸、Redis 缓存零 SQL/陈旧缓存/宕机降级/吊销后拒绝 304、历史旧目录回退兼容、应用与 Uvicorn 日志脱敏。
- `backend/tests/test_superagent_turn_fencing_and_recovery.py`（3 个综合用例）：P4-A 租约过期迟到写入/失败围栏与租约续期、P4-B 跨会话与长前缀任务幂等键隔离及两类崩溃检查点恢复、P4-C 预算租约续期/过期延迟核销拒收/估算与权威账单分离。
- 原有 103 项基线回归（含 91 表治理基线、定时 CI Git/Allure/飞书 Mock Webhook 回归、双真实 RQ 进程竞争与 OCI 沙箱守卫）全部通过，总计 **`110 passed`**。

### 3.2 SuperAgent 5 条 Playwright 浏览器旅程复验（5/5 PASS）

在隔离测试栈（`ENVIRONMENT=test`，`testplatform_v2_test` + Redis DB 3）上重新执行全部 5 条旅程，全部通过：

```text
  ✓  1 e2e/superagent-release-hardening.spec.ts:44:1 › V0/V1/V4 长对话游标分页、暗色全局菜单修复、A->B 切页竞态与瞬时 502 草稿保留 (22.2s)
  ✓  2 e2e/superagent-release-hardening.spec.ts:184:1 › V2/V3/V4 不确定审批人工对账界面与估算/权威账单分离展示验收 (19.6s)
  ✓  3 e2e/superagent-usability.spec.ts:23:1 › 对话优先首页、零任务污染追问、任务过渡、窄屏与双主题验收 (8.3s)
  ✓  4 e2e/superagent-usability.spec.ts:81:1 › 业务页持久上下文助手、友好上下文名称、刷新恢复与跨项目隔离 (8.5s)
  ✓  5 e2e/superagent-usability.spec.ts:145:1 › 三栏协作工作台：可折叠右栏、诊断页签与结构化草稿编辑入库 (7.6s)
  5 passed (1.1m)
```

---

## 4. 优化后实景浏览器截图证据

- 300 用例优化后概览：[optimized_allure_300_overview.png](screenshots/optimized_allure_300_overview.png)
- 300 用例优化后失败详情与附件：[optimized_allure_300_failed_detail.png](screenshots/optimized_allure_300_failed_detail.png)
- 2,000 用例优化后概览：[optimized_allure_2000_overview.png](screenshots/optimized_allure_2000_overview.png)
- 2,000 用例优化后失败详情与附件：[optimized_allure_2000_failed_detail.png](screenshots/optimized_allure_2000_failed_detail.png)
