# SuperAgent V2 可靠性加固与发布验证 — 实施进度台账

- **工作分支**：`feature/v2-superagent-release-hardening`（基于 `feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413` 切出；`rebuild/v2 @ 94d3a76` 与 `main` 未改动）
- **范围严守**：严格聚焦 SuperAgent V0–V5 可靠性加固与验证；不修改 Codeup 检出、定时 Cron 调度、Allure 发布、飞书通知、凭据页面及独立审计日志页面；未跟踪文件 `.idea/`、`data/`、`docs/v2/superagent/SuperAgent-Implementation-Brief.docx` 原样保留。
- **当前状态**：进行中（基线核实完成，进入 V0–V5 依赖顺序交付）

## 阶段执行总览

| 阶段 | 优先级 | 状态 | 核心交付与提交锚点 |
| --- | --- | --- | --- |
| 基线核实与缺陷复现 | 前置 | 已完成 | 确认 6 项高危/中危缺陷源码位置，初始化 `findings.md` 与 `progress.md` |
| **V0** 长会话分页与竞态防护 | P0 | 待实施 | 最新页默认加载、稳定 `before` 游标分页、前端请求归属与草稿保留 |
| **V1** 消息幂等与单次 Auto 路由 | P0 | 待实施 | `client_message_id` 持久化轮次幂等与结果重放、消除 Auto 双重路由 |
| **V2** 审批消费、工具回执与不确定态 | P0 | 待实施 | 审批状态与执行回执解耦、失败/不确定态显式落盘、续跑权限与版本重验 |
| **V3** 逐请求预算预占与租约一致性 | P0 | 待实施 | `WrapperModel` 逐请求预占、`Decimal` 精确成本口径、`FOR UPDATE` 排他行锁、会话伪任务防绕过 |
| **V4** 定向交互打磨、主题修复与隔离验证 | P1 | 待实施 | 历史加载/发送态/审批不确定态/用量展示、全局暗色 Menu 令牌修复、OCI 与多进程 RQ 验证 |
| **V5** 全量门禁回归与外部验收清单 | 发布门禁 | 待实施 | L01–L06 实测输出、Playwright 截图与 Trace、E01–E05 诚实标定与发布结论 |
