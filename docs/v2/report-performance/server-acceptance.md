# 服务器端受控验收移交清单（S01–S06）

> **当前状态**：`SERVER ACCEPTANCE PENDING`（本地门禁与容器压测不可替代真实生产/预发域名、TLS/HTTP/2、真实飞书客户端与真实 LLM/MCP 实测）  
> **执行责任人**：项目负责人 / 授权运维人员（Owner）  
> **安全红线**：本清单及验收留存证据严禁包含真实公开分享 Token、Codeup 凭据、飞书 Webhook/加签密钥、LLM API Key 或 HAR 原始未脱敏认证头。

---

## 1. 分阶段受控上线顺序（Staging → Production）

1. **现场摸底与备份**：记录当前已部署 Commit SHA、外层 TLS 终止器（Nginx/LB 版本）、内层 Nginx 配置、现有共享卷挂载点、磁盘余量与 `PUBLIC_REPORT_BASE_URL` / `PUBLIC_APP_BASE_URL`；备份 PostgreSQL、`.env`、Nginx 配置与报告元数据。
2. **确认独立只读挂载**：创建独立报告卷（仅存放 Allure 解压报告，绝不挂载通用 `storage` 卷），RW 挂载至 `backend`/`rq-worker`/`scheduler` 的 `ALLURE_REPORT_ROOT=/data/allure-reports`，`:ro` 挂载至消费 `X-Accel-Redirect` 的 Nginx `/srv/allure-readonly`。
3. **分步灰度验证**：
   - 第一步：先仅开启 **P1 压缩 + Keep-Alive + 日志脱敏**（`V2_ALLURE_STATIC_OFFLOAD_ENABLED=false`、`V2_ALLURE_AUTH_CACHE_ENABLED=false`），对比 S01 基线；
   - 第二步：开启 **P2 静态卸载**（`V2_ALLURE_STATIC_OFFLOAD_ENABLED=true`），验证 `X-Accel-Redirect`、安全头、MIME、历史旧链接回退与直访 `/_internal_allure/` 404；
   - 第三步：按需开启 **P3 授权缓存**（`V2_ALLURE_AUTH_CACHE_ENABLED=true`、`TTL=45s`），验证吊销即时失效。

---

## 2. 负责人验收核对表（S01–S06）

| 编号 | 验收项 | 具体执行动作与量化通过标准 | 状态 | 验收人 / 时间 / 脱敏证据 |
| --- | --- | --- | --- | --- |
| **S01** | **原始服务器基线留档** | 使用 1 条真实历史报告（不暴露原 Token），在升级前采集脱敏 HAR、安全 `curl` 计时（`index.html`/`app.js`/`styles.css`/`widgets/summary.json`）及服务器 API/Nginx CPU 与 DB 活跃连接基线。 | **PENDING** | 待填写 |
| **S02** | **候选版本部署与传输校验** | 部署候选镜像与配对 Nginx 配置（沿用现有 HTTPS 域名）；核验边缘 HTTPS ALPN/HTTP/2（按 Nginx 版本选用兼容语法）、Gzip `Content-Encoding`/`Vary`（PNG/ZIP 不重复压缩）、`X-Accel-Redirect` 生效、`/_internal_allure/` 外访返回 404、应用与 Nginx 日志零明文 Token。 | **PENDING** | 待填写 |
| **S03** | **真实 Codeup 手动与定时回归** | 分别触发 1 次手动与 1 次定时（`Asia/Shanghai`）受控 Codeup 流水线运行，覆验证例通过与失败两种结果均正常发布不可变 Allure 报告与权威口径统计，Cron 不重叠且无任务饥饿。 | **PENDING** | 待填写 |
| **S04** | **真实飞书卡片与多端实测** | 接收真实飞书群卡片，在桌面浏览器与飞书客户端/移动端（如可用）打开报告；采集升级后冷/热缓存耗时与 10–20 并发观众实测数据，核对目标（同网入口 TTFB p95 ≤ 500 ms；300 用例冷首屏 p95 ≤ 3 s；2,000 用例冷首屏 p95 ≤ 5 s；热导航 p95 ≤ 2 s；无 4xx/5xx/超时）。 | **PENDING** | 待填写 |
| **S05** | **历史兼容、附件与吊销闭环** | 验证历史旧版本链接仍可正常访问（回退路径兼容）、历史趋势图/失败用例详情/大附件加载正常；吊销 1 条一次性测试分享链接，确认再次请求及携带旧 ETag 的条件请求均立即返回 `404`。 | **PENDING** | 待填写 |
| **S06** | **SuperAgent 外部验收（E01–E05）与 CI 非回归** | 执行 [external-acceptance.md](../superagent/release-hardening/external-acceptance.md) 中的 E01–E05（真实商业 LLM 流式与账单核对、真实受控 MCP 审批与不确定态对账、弱网/多标签页断线恢复、多副本 RQ `kill -9` 恢复与租约竞争、隔离宿主 OCI 沙箱实跑），并复核既有流水线配置与审计 UI 无回归。 | **PENDING** | 待填写 |
