# SuperAgent 产品可用性与执行闭环 — 已知问题与待外部验证项

## 1. 阻断生产放行的外部验证项（当前保持 `LOCAL READY / EXTERNAL VALIDATION PENDING`）

| 编号 | 项目 | 当前状态 | 需项目负责人在授权环境执行的动作 |
| --- | --- | --- | --- |
| E01 | 真实多供应商模型联调 | 待验证 | 在授权服务器模型中心配置至少两个不同厂商的真实对话模型（如快模型作 Supervisor、强模型作 Planner/Worker/Reviewer），执行结构化规划、多 Worker 并行、流式回复与真实供应商 Token/成本对账。 |
| E02 | 真实外部 MCP Server 审批闭环 | 待验证 | 注册真实外部 MCP 服务并配置本地 `tool_policies_json` 风险策略，在真实模型调用路径上验证发现、审批挂起、批准/拒绝同历史续跑及进程重启防重放。 |
| E03 | 多进程 RQ 物理强杀演练 | 待补充 | 已在单机持久化测试库验证过期租约回收、旧租约 `stale_claim` 拒写与孤儿 `review_pending` 自动恢复；建议在目标服务器双 `rq worker` 进程下执行 `kill -9` 演练留档。 |
| E04 | 生产主机 OCI 镜像固定 | 本地已证，目标机待配 | 本机 Docker 29.8.2 已实测通过不可变摘要镜像隔离；生产主机部署时需在环境变量配置目标机的 `SCRIPT_ISOLATION_BACKEND=oci` 与 `SCRIPT_OCI_ALLOWED_IMAGES`（带 `@sha256:...` 摘要）及可选自定义 seccomp 策略。 |

## 2. 观察到的次要优化项（非阻断）

1. **平台全局深色模式侧栏 Menu**：`chat-conversation-dark-1440.png` 显示本次新增的 SuperAgent 对话首页、侧栏会话列表、输入器与消息气泡均已完美适配深色主题令牌；但既有全局 `PlatformLayout` 内的 AntD 左侧导航 `Menu` 子项底色仍沿用旧 `designTokens.ts` 浅色配置（属于平台公共底座既有样式，本轮未越界修改）。
2. **Vite 开发态 Monaco SourceMap 提示**：开发模式打开草稿页签时 Vite 日志会打印 `monaco-editor/min/vs/loader.js.map` 缺失警告，不影响功能与生产构建（生产构建 `vite build` 零错误且完整复制了 Monaco 静态资源）。
3. **保留的既有未跟踪目录**：仓库根目录原有 `.idea/`、`data/` 与 `docs/v2/superagent/SuperAgent-Implementation-Brief.docx` 均原样保留未改动或提交。
