# Knowledge Center V2 生产路径集成 — 发布判定（Release Decision）

> **发布状态**：**`LOCAL READY / SERVER ACCEPTANCE PENDING`（特性开发已冻结，仅待授权 Staging S01–S11 验收）**  
> **工作分支**：`feature/knowledge-center-production-integration`  
> **基线远端 HEAD**：`cced3820c12f7fa5fd77a4d520cc0e84f7ef7102`（实现基线 `a3829f60c2925d4e8d226a43bda7304f7061a2a4`）  
> **权威测试实现 SHA**：`ef240049d904aa6b63d87a5b09492fee3c469cd6`（包含 IC01–IC08 生产集成与 Final Budget Safety Closure F01–F07）  
> **祖先链**：Runtime Reliability (`dbaf70d`) → Knowledge Center V1 (`5e7570c`) → Knowledge Center V2 Hardening (`a3829f6` / `cced382`) → Production Integration (`af5bd91` → `20029b3` → `550fe25`) → Final Budget Safety Closure (`ef24004`)  
> **远端与保护分支状态**：已推送隔离特性分支至 `origin/feature/knowledge-center-production-integration` 供评审；**未合并 `main`、未部署生产环境、未发起任何未授权真实模型付费调用**。

## 1. 门禁与验收摘要

- **IC01–IC08 + Final Budget Safety Closure（F01–F08）**：全部通过真实生产路径（HTTP API → 持久化 Job → 已注册 Worker → 统一摘要引擎 → 严格 fail-closed 预算门禁 → 分片检查点 → 确定性围栏发布 → 真实定时调度补偿 → 前端/SuperAgent）修复并验证。
- **同 SHA 全量本地门禁（IT26 / IT27）**：在不可变实现 SHA `ef240049d904aa6b63d87a5b09492fee3c469cd6` 上一次性执行 `caffeinate -i python3 scripts/quality_gate.py`，**11/11 PASS**，后端全量回归 **`374 passed, 0 failed`**（退出码 `0`）。
- **端到端与性能（IT24–IT25 / Section 12）**：
  - Chromium Playwright 真实前后端端到端验收通过（零 console/page errors）；
  - 305 文档 / 2,141 章节基准：`0 LLM calls`、Peak RSS `393.53 MB`、`overview` p95 `34.43 ms`、`preview` p95 `88.97 ms`，全部优于目标阈值。
- **数据库兼容性**：**0 新增业务表（保持 103 张表不变）、0 新增 Alembic 迁移脚本**，Alembic 单一 head 与空库/升级/降级/重升级全通过。

## 2. 尚未执行的外部/服务器阻塞项（阻断升级为 `SERVER VERIFIED`）

以下项目需在授权 Staging 主机、批准的真实模型计费预算与跨浏览器环境下执行，当前如实标记为 **`NOT RUN`**，未执行前**不得升级为 `SERVER VERIFIED / RELEASE CANDIDATE`**：
1. **IT28 / S01–S11**：授权独立 Staging 主机上的跨进程 RQ `SIGKILL` 硬杀恢复（S05）、批准真实 Chat Provider 质量与计费验收（S04）、2,000+ 用例流水线+SuperAgent+索引+摘要混合并发负载（S09）、TLS/反向代理 SSE 重连与 Firefox/WebKit 跨浏览器矩阵（S10）、全量备份恢复与回滚演练（S02/S11）。

## 3. 特性冻结与下一步授权动作

- **特性冻结**：自本收口完成起冻结 Knowledge Center V2 特性开发，不再引入新特性或重构。
- **维护者下一步授权动作**：
  1. 审阅远端分支 `origin/feature/knowledge-center-production-integration`（测试实现 SHA `ef240049d904aa6b63d87a5b09492fee3c469cd6`）；
  2. 授权在独立 Staging 环境部署候选 SHA 并按 [server-acceptance.md](server-acceptance.md) 执行 S01–S11；
  3. S01–S11 全部实测通过并归档证据后，由维护者评审升级为 `SERVER VERIFIED / RELEASE CANDIDATE` 并决定是否合入受保护分支。
