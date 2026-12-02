# SuperAgent 遗留项冻结与延期台账（CI-0）

> **基线提交**：`feature/v2-superagent-production-readiness @ 3bb1899`（2026-12-02）  
> **当前发布结论**：**HOLD（保持不变）**  
> **范围说明**：本轮任务聚焦「定时 CI 流水线、真实 Allure 报告在线发布与飞书卡片推送」（CI-0–CI-5）。SuperAgent 自主执行整改项在此冻结并标记为**延期（Deferred）**，严禁将未完成的 SuperAgent 脚本沙箱用于可信 API 回归 CI 链路。

---

## 1. 延期项清单（F0–F6）

| 编号 | 延期事项 | 当前状态 | 说明与边界 |
| --- | --- | --- | --- |
| **F0** | 权限/幂等性与 Auto 模式审批闭环 | Deferred（未解决） | 保留现有 `auto` 路由与幂等键行为，不纳入本轮 CI 改造 |
| **F1** | 持久化规划与评审恢复（Durable Planning / Review Recovery） | Deferred（未解决） | 保留既有 `review_pending` 门禁，双 RQ 进程崩溃恢复演练延期 |
| **F2** | Worker 审批续跑（Worker Approval Continuation） | Deferred（未解决） | 真实供应商上的延迟审批同历史续跑延期 |
| **F3** | OCI 脚本沙箱隔离（OCI Script Sandbox） | Deferred（未解决） | 生产环境维持 `SCRIPT_SANDBOX_UNAVAILABLE`，本轮可信 CI 流水线不复用该未完成沙箱 |
| **F4** | 预算与模型供应商并发治理（Budget / Provider Concurrency） | Deferred（未解决） | 跨项目 Redis 供应商并发限额与账单对账延期 |
| **F5** | 领域编辑器与事务性产物（Domain Editors & Transactional Artifacts） | Deferred（未解决） | 完整业务库文件写入中断补偿演练延期 |
| **F6** | 真实模型供应商发布验收（Real-Model Release Validation） | Deferred（未解决） | 真实双模型追踪、真实 MCP 调用及多宽度双主题浏览器回归延期 |

---

## 2. 既有能力保留承诺

1. 本轮定时 CI 流水线完全不调用 LLM，不修改 `backend/app/modules/agents/` 下的既有 SuperAgent 路由、审批、预算与脚本隔离门禁。
2. `docs/v2/superagent/readiness-release.md` 中的 **HOLD** 结论保持有效，不因本轮 CI-0–CI-5 本地验收通过而解除。
3. 所有现有 SuperAgent 后端回归测试将在本轮 L09 全量门禁中继续执行并通过，确保无回归破坏。
