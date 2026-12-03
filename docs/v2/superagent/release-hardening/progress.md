# SuperAgent V2 可靠性加固与发布验证 — 实施进度台账

- **工作分支**：`feature/v2-superagent-release-hardening`（基于 `feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413` 切出；`rebuild/v2 @ 94d3a76` 与 `main` 均未改动）
- **范围严守**：严格聚焦 SuperAgent V0–V5 可靠性加固与发布验证；未修改 Codeup 检出、定时 Cron 调度、Allure 发布、飞书通知、凭据页面与独立审计日志页面；工作区未跟踪项 `.idea/`、`data/`、`docs/v2/superagent/SuperAgent-Implementation-Brief.docx` 保持原样未触动。
- **最终本地结论**：**`LOCAL READY / EXTERNAL VALIDATION PENDING`**（本地门禁 L01–L06 及 10/10 质量门禁全部通过；外部真实供应商/MCP/受控服务器验收 E01–E05 诚实标定为 `PENDING`）。

## 阶段执行总览

| 阶段 | 优先级 | 状态 | 提交锚点 | 核心交付与验证结果 |
| --- | --- | --- | --- | --- |
| 基线核实与缺陷复现 | 前置 | 已完成 | `47d8a99` | 核实基线 9 项缺陷与 1 项安全合规基线，后续在 V4/V5 实测中额外捕获并修复 4 项并发/运行时隐藏缺陷，完整记录于 `findings.md` |
| **V0** 长会话分页与竞态防护 | P0 | 已完成 | `47d8a99` | 91 表零新增表可逆迁移 `add_superagent_reliability_cols`、最新页默认加载（50 条）与校验型 `before` 游标分页、前端不可变请求归属令牌、按会话草稿保留与 403/404 故障区分 |
| **V1** 消息幂等与单次 Auto 路由 | P0 | 已完成 | `bbb3804` | `client_message_id` 原子轮次状态机、409 负载冲突与并发标签页保护、`GET .../turns/{client_message_id}` 快照恢复、`ValidatedRouteHandoff` 消除 Auto 双重 Supervisor 路由 |
| **V2** 审批消费、工具回执与不确定态 | P0 | 已完成 | `6bfc1fb` | 审批状态与执行分离（`approved -> executing -> executed / failed / uncertain -> resumed`）、持久化 `operation_id + claim_token` 围栏、先落回执再续跑模型、fail-closed 权限/策略/版本/非终态重验、不确定态人工对账（禁盲目重试） |
| **V3** 逐请求预算预占与租约一致性 | P0 | 已完成 | `b3e42fb` | `BudgetEnforcingModel(WrapperModel)` 逐请求拦截与 `max_tokens` 钳制、`Decimal`（`1e-6`）精确记账、区分估算成本与权威账单成本（无权威字段为 `None`）、`uncertain_cost_usd` 保守保留、纯会话路径落库防绕过 |
| **V4** 定向交互打磨、主题修复与隔离验证 | P1 | 已完成 | `e944266` | 共享 `designTokens.ts` 与 `PlatformLayout.tsx` 修复全局暗色模式 AntD Menu/顶栏令牌、对话轮次状态与可读预算/定价错误映射、不确定审批人工对账界面、用量/估算/权威账单分离展示、真实 OCI 超时强杀零残留与双真实 RQ Worker 进程并发竞争验证 |
| **V5** 全量回归、Playwright 验收与发布文档 | 发布门禁 | 已完成 | `9e90254` + 文档提交 | 同步 `frontend/openapi.json` 与 `src/api/schema.d.ts`；修复 Playwright/全量测试暴露的 3 项隐藏问题（StrictMode `unmountedRef`、`StreamedResponse.usage` 属性读取、PG `FOR NO KEY UPDATE` 行锁防外键自死锁）；5/5 Playwright 用例（含 `--trace=on` 与 11 张实测截图）及 10/10 `quality_gate.py`（103 passed）全通过 |
