# SuperAgent V2 可靠性加固与发布验证 — 实施进度台账

- **工作分支**：`feature/v2-superagent-release-hardening`（基于 `feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413` 切出；`rebuild/v2 @ 94d3a76` 与 `main` 未改动）
- **范围严守**：严格聚焦 SuperAgent V0–V5 可靠性加固与验证；不修改 Codeup 检出、定时 Cron 调度、Allure 发布、飞书通知、凭据页面及独立审计日志页面；未跟踪文件 `.idea/`、`data/`、`docs/v2/superagent/SuperAgent-Implementation-Brief.docx` 原样保留。
- **当前状态**：进行中（基线核实完成，进入 V0–V5 依赖顺序交付）

## 阶段执行总览

| 阶段 | 优先级 | 状态 | 核心交付与提交锚点 |
| --- | --- | --- | --- |
| 基线核实与缺陷复现 | 前置 | 已完成 | 确认 9 项缺陷与 1 项安全基线合规，落盘 `findings.md` 与 `progress.md` |
| **V0** 长会话分页与竞态防护 | P0 | 已完成 (`47d8a99`) | 91 表零新增表可逆迁移 `add_superagent_reliability_cols`、最新页默认加载与校验型 `before` 游标分页、前端不可变请求归属令牌/草稿保留/403-404 区分及 260 条长会话回归通过 |
| **V1** 消息幂等与单次 Auto 路由 | P0 | 已完成 (`bbb3804`) | `client_message_id` 原子轮次状态机、409 负载冲突与并发标签页保护、`turns/{id}` 快照恢复、`ValidatedRouteHandoff` 消除 Auto 双重路由（6/6 回归通过） |
| **V2** 审批消费、工具回执与不确定态 | P0 | 验证中 | `approval_execution.py` 审批/executing 租约/回执先于续跑落盘/权限版本重验/不确定态人工对账与故障注入测试 |
| **V3** 逐请求预算预占与租约一致性 | P0 | 待实施 | `WrapperModel` 逐请求预占、`Decimal` 精确成本口径、`FOR UPDATE` 排他行锁、会话伪任务防绕过 |
| **V4** 定向交互打磨、主题修复与隔离验证 | P1 | 待实施 | 历史加载/发送态/审批不确定态/用量展示、全局暗色 Menu 令牌修复、OCI 与多进程 RQ 验证 |
| **V5** 全量门禁回归与外部验收清单 | 发布门禁 | 待实施 | L01–L06 实测输出、Playwright 截图与 Trace、E01–E05 诚实标定与发布结论 |
