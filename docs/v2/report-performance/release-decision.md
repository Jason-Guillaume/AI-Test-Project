# 本地发布就绪裁决报告（Allure 报告性能优化与 SuperAgent 稳定性加固）

## 最终本地判定

> **本地放行裁决**：**`LOCAL READY / SERVER ACCEPTANCE PENDING`**  
> **特性分支**：`feature/v2-allure-perf-agent-stabilization`（未合并、未修改 `main` / `feature/v2-superagent-release-hardening`）  
> **基线提交**：`feature/v2-superagent-release-hardening @ 6cf244feba8cb35f60d5f35c7d50d96844a2b06d`  
> **阶段提交记录**：
> - `0cfa6ba` — P0–P3：Allure 报告性能基线、Nginx Gzip/Keep-Alive/只读静态卸载、单次关联鉴权、可失效 Redis 缓存与全链路日志脱敏
> - `6cad7ca` — P4：SuperAgent 会话轮次租约围栏（`attempt_epoch`/`attempt_token` CAS）、会话隔离抗截断任务幂等键与崩溃检查点恢复
> - `a12a77f` — P4 治理清理：函数长度拆分以满足 ≤ 80 行工程门禁
> - 文档收尾提交 — P5：`docs/v2/report-performance/*`、`deployment-runbook.md` 与 `findings.md`
> **数据库表基线**：**维持 91 张表零新增、零强制结构迁移**

---

## 1. 门禁核验总览（Go / No-Go）

| 类别 | 门禁项 | 状态 | 关键实测依据 |
| --- | --- | --- | --- |
| 本地门禁 | **P0 基准建档** | **PASS** | 真实 pytest + Allure 2.32.2 生成 300/2,000 用例不可变包；实证发现 3 SQL/资产、2.30 MB 零压缩及 20 并发 DB/线程池互锁导致 20/20 超时（`/readyz` 阻塞 25.9s） |
| 本地门禁 | **P1–P3 交付与安全** | **PASS** | 传输体积 -58.9%（冷）/ -99.92%（热 304），单资产 SQL 3 → 1（缓存命中 0），20 并发成功率 0% → **100%**（p95 3.67s / 4.21s，0 错误）；真实 Nginx+FastAPI+PG16+Redis7 13/13 安全与回退开关测试全通过；双端零明文日志 |
| 本地门禁 | **P4 Agent 定向加固** | **PASS** | 实证复现并闭环 P4-A（过期租约迟到写入覆盖与重复消息）与 P4-B（跨会话幂等键碰撞与崩溃重试重复执行），核验 P4-C 延迟核销与账单隔离；3/3 新增专项测试 + 7/7 既有 V1–V3 测试全通过 |
| 本地门禁 | **P5 质量门禁与浏览器回归** | **PASS** | `quality_gate.py` **10/10 全绿**（`110 passed` 后端全量测试、Alembic 空库升降级、OpenAPI 一致、前端 TS/ESLint/单测全过）；Playwright SuperAgent 5 条旅程 **5/5 PASS（1.1m）** |
| 外部门禁 | **S01–S05 生产/预发服务器 Allure 与飞书验收** | **PENDING** | 真实服务器基线、公网 TLS/HTTP/2、真实 Codeup 定时触发、真实桌面/移动飞书客户端实测与吊销验收，移交项目负责人按 [server-acceptance.md](server-acceptance.md) 执行 |
| 外部门禁 | **S06（E01–E05）外部真实 LLM/MCP/多副本 RQ/OCI 验收** | **PENDING** | 真实商业模型账单、受控 MCP 审批、弱网恢复、多副本 RQ `kill -9` 与隔离宿主 OCI 实跑，移交项目负责人按 [external-acceptance.md](../superagent/release-hardening/external-acceptance.md) 执行 |

---

## 2. 诚实边界与上线建议

1. **未声称外部已验项**：本次所有指标均在本地 Docker Desktop 回环网络与受控测试桩（含飞书 Mock Webhook 与 `test_double`）上实测获得，**不代表真实公网延迟、真实飞书客户端缓存行为或商业 LLM/MCP 线上行为**。
2. **推荐上线节奏**：由负责人在受控测试/预发环境按 [server-acceptance.md](server-acceptance.md) 与 [deployment-runbook.md](../ci-delivery/deployment-runbook.md) 执行 **S01 基线 → P1 压缩 → P2 静态卸载 → P3 授权缓存** 分步灰度；若触发 [rollback.md](rollback.md) 中任一回退条件，通过环境变量开关即可秒级回退至纯授权 `FileResponse` 与直连 DB 鉴权，零数据损失。
3. **最终放行权**：合并至主分支与生产部署权限完全归属项目负责人，待 S01–S06 全部签字通过后方可解除 `SERVER ACCEPTANCE PENDING`。
