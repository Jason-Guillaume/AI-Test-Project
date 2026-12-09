# 服务器部署交接与验收清单（Server Handoff）

- **目标分支**：`feature/v2-realtime-operational-excellence`
- **禁止擅自部署**：本轮仅完成本地代码整改、全量本地门禁与浏览器验收，**未对远程服务器执行任何部署或数据库变更**。

## 服务器升级与验收步骤

1. **备份当前生产/预发数据库**（`pg_dump`），确认 `alembic_version.version_num` 为 `VARCHAR(32)`。
2. **拉取最新候选提交**并安装依赖：
   - 后端：`cd backend && .venv/bin/pip install -r requirements.txt`
   - 前端：`cd frontend && npm ci && npm run build`
3. **执行 Alembic 迁移**（严禁手动改表或 `stamp`）：
   ```sh
   cd backend && .venv/bin/python -m alembic upgrade head
   ```
   预期从 `harden_execution_security` 平滑升级至 `add_web_assets_and_bindings`（27 字符 `<= 32`）。
4. **启动多进程服务与 Redis**，执行以下**仅限目标环境的外部验收项**：
   - 真实外部 LLM 供应商流式对话、断线重连与取消（按调用预算控制）；
   - 真实多进程 Worker + API 进程异常退出 / 容器重启 / 租约过期对账验证；
   - 目标内网白名单地址的真实 Playwright UI 资产执行（截图、Trace 与产物下载）；
   - 真实飞书 Webhook 通知投递与重发；
   - 安装 `npx playwright install firefox webkit` 后补跑 Firefox / WebKit 浏览器兼容回归。
