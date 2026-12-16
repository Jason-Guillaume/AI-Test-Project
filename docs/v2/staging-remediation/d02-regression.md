# D02 回归验证报告（LD-D02-01 ~ LD-D02-06）

- **绑定代码 SHA**：`fd32ba8726e5a70063adef80dfa3d41b3ecb8ddb`（D02 修复 commit：`fd32ba8`）
- **修复文件**：`deploy/compose.production.yml`、`backend/tests/test_production_readiness.py`
- **镜像**：`redis:7.4.2-alpine`

---

## 预登记恢复期限（基于实际 Compose 与应用配置）
- Redis healthcheck：`interval: 5s, retries: 12`（最长探测窗口 60s；正常重启后 1~2 个周期即 5~10s 恢复 healthy）。
- Backend `/readyz`：每次探测超时 1s、无退避重试；Redis 恢复后下次健康检查（`interval: 10s`）内恢复 ready。
- Scheduler 分布式锁：`SCHEDULER_LOCK_TTL_SECONDS=30`，续期间隔 10s；断连后按既有 30s TTL 自动重新竞争获锁，60s 周期恢复 pending auto-summary 补偿。

---

## 回归矩阵与实测结果

| ID | 场景 | 实测结果 | 详细证据 |
|---|---|---|---|
| **LD-D02-01** | 基线 Compose cold start 后同容器 stop/start | **PARTIAL / ENV-LIMITED** | 基线容器 `7fcd3d4d3ba8...` 复现了 `/tmp` `drwxrwxrwt root:root` + `/tmp/redis.conf` `-rw------- redis:redis`；因 macOS Docker Desktop VM 默认 `fs.protected_regular=0`，未在本地触发内核 `EACCES`，根因已与服务端日志完全对应，待 Linux Staging 实网复核。 |
| **LD-D02-02** | 修复版 cold start + 连续 2 次同容器 `stop/start` | **PASS** | 同一 Container ID `3ecd3b3543ee80bcf5d35d7ab572dd78c2eb9f7ad00f3d0f0a933982d3350a77`、同一 Volume `atp-d02-green_atp_v2_redisdata:/data`，无 recreate、无手工修权限：`RestartCount=0`、`ExitCode=0`、无 `Permission denied`、2 次均在 **6 秒** 内恢复 `healthy` 且 `PING -> PONG`。 |
| **LD-D02-03** | 写入持久化标记与队列数据后连续 2 次重启 | **PASS** | 重启前写入 `SET atp:d02:persist_marker "d02-verified-v1"`、`RPUSH atp:d02:job_queue "job-101"`；第 1 次与第 2 次同容器重启后均完整读回 `d02-verified-v1` 与 `job-101`，卷身份不变，无数据丢失。 |
| **LD-D02-04** | 队列中断、UNKNOWN、fencing、重派与取消语义 | **PASS** | `tests/test_queue_reconciliation.py` 6/6 全通过（含 `UNKNOWN` 保留所有权、并发恢复、stale claim fencing、单次 RQ 故障隔离）。 |
| **LD-D02-05** | Scheduler 锁恢复与周期补偿 | **PASS** | `tests/test_scheduled_ci_scheduler_and_feishu.py` + `tests/knowledge/test_budget_safety_closure.py::test_f06_auto_summary_reconcile_scheduler_entrypoint` 全通过。 |
| **LD-D02-06** | 安全、权限、认证、网络隔离与日志脱敏检查 | **PASS** | `deploy/check_production.py` PASS；`test_production_readiness.py` 26/26 PASS（含新增 D02 契约断言）；`PID 1` 为非 root `redis`；`/run/redis` `0750 root:redis`；`/run/redis/redis.conf` `0600 redis:redis`；未认证 `redis-cli ping` 返回 `NOAUTH Authentication required.`；`Ports=map[6379/tcp:[]]`（未对外暴露）；容器日志与进程列表 0 明文密码泄露。 |

---

## 修复版同容器重启 UTC 时间线实测（`atp-d02-green`）

| 阶段 | UTC 时间 | 耗时 | 容器 ID（前 12 位） | Volume | Status / Health | RestartCount | 持久化核验 |
|---|---|---|---|---|---|---|---|
| Cold Start 启动 | `2026-12-16T03:14:44Z` | — | `3ecd3b3543ee` | `atp-d02-green_atp_v2_redisdata:/data` | starting | 0 | — |
| Cold Start 就绪 | `2026-12-16T03:14:51Z` | 7s | `3ecd3b3543ee` | `atp-d02-green_atp_v2_redisdata:/data` | running / healthy | 0 | 写入 `persist_marker` & `job_queue` |
| 第 1 次 `stop/start` | `2026-12-16T03:14:51Z` -> `03:14:57Z` | 6s | `3ecd3b3543ee`（未变） | 同上（未变） | running / healthy | 0 | `d02-verified-v1` / `job-101` 完整 |
| 第 2 次 `stop/start` | `2026-12-16T03:14:57Z` -> `03:15:03Z` | 6s | `3ecd3b3543ee`（未变） | 同上（未变） | running / healthy | 0 | `d02-verified-v1` / `job-101` 完整 |

## 修复后容器内目录与进程实测摘要
- 目录权限：`drwxr-x--- 2 root redis /run/redis`（父目录 `/run` 为 `drwxr-xr-x 1 root root`，无 sticky bit、非 world-writable）
- 配置文件权限：`-rw------- 1 redis redis /run/redis/redis.conf`
- 运行进程：`PID 1 redis redis-server *:6379`（命令行不含密码）
- 脱敏检查：`NO_PASSWORD_IN_LOGS=OK`、`NO_PERMISSION_DENIED=OK`
