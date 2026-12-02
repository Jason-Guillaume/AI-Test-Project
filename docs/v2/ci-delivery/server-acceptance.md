# 服务器端验收移交清单（S01–S07）

> **当前总状态**：`SERVER ACCEPTANCE PENDING`（本地开发仅完成 `LOCAL READY` 门禁，禁止以本地夹具冒充生产/服务器验收通过）  
> **执行责任人**：平台运维 / 项目负责人（Owner）  
> **安全红线**：本清单及留存证据中严禁写入真实密码、Codeup Token、SSH 私钥或飞书 Webhook/加签密钥。

| 编号 | 验收项 | 负责人验收动作与通过标准 | 状态 | 验收人 / 时间 / 脱敏证据 |
| --- | --- | --- | --- | --- |
| **S01** | **部署与迁移** | 备份现有数据库、配置与产物存储；执行 `alembic upgrade head` 升级至 `add_scheduled_ci_delivery`；部署含固定版本 Java 17 + Allure 2 CLI 的 API、RQ Worker、独立 `scheduler_entry` 与持久化存储卷；调用 `/api/v1/projects/{id}/pipelines/runner-preflight` 确认 `ready=true`；保留上一版本镜像与回退预案。 | **PENDING** | 待填写 |
| **S02** | **既有域名与反向代理** | 经负责人审批后复用现有 DNS、TLS 证书与 Nginx 反向代理；配置 `PUBLIC_APP_BASE_URL`（及可选隔离报告域 `PUBLIC_REPORT_BASE_URL`）；确认保留既有路由且外部真实客户端网络可通过 HTTPS 完整加载 Allure 静态资源（`index.html`、`app.js`、`widgets/summary.json`）。 | **PENDING** | 待填写 |
| **S03** | **真实 Codeup 接入** | 在项目凭据库配置最小权限（只读）Codeup HTTPS Token 或 SSH Deploy Key，配置 `ALLOWED_GIT_HOSTS=codeup.aliyun.com`；绑定目标分支并手动触发一次真实运行；核对 `PipelineRun.resolved_commit_sha` 与远端分支最新提交 SHA 完全一致。 | **PENDING** | 待填写 |
| **S04** | **在线 Allure 报告验收** | 在飞书接收人实际办公网络下打开卡片中的版本化 Allure 链接；验证新旧两次运行链接独立且旧报告仍可打开、附件与历史趋势正常加载；测试吊销或过期分享链接返回 404 且跨项目访问被拒绝。 | **PENDING** | 待填写 |
| **S05** | **真实飞书群卡片推送** | 在项目通知渠道配置真实飞书群机器人 Webhook 与加签密钥（加密落库），确认未审批前保持 `notify_mention_all=false`；触发一次运行，在桌面端与移动端飞书群核对卡片状态色、用例统计、通过率及直达 Allure 报告链接可用。 | **PENDING** | 待填写 |
| **S06** | **真实定时调度连续性** | 在测试环境启用真实定时调度（如 `Asia/Shanghai`），至少观察连续两次按时触发；确认无重叠并发与重复推送；在调度窗口期间重启 `scheduler_entry` 与 RQ Worker，确认恢复后连续性正常且无重复构建。 | **PENDING** | 待填写 |
| **S07** | **签字归档** | 归档脱敏截图、运行 ID、时间戳、Commit SHA、飞书返回业务码与群收件回执；逐项记录 PASS/FAIL，确认全部通过后方可解除 `SERVER ACCEPTANCE PENDING`。 | **PENDING** | 待填写 |
