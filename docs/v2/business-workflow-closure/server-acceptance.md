# 真实服务器上线前验收手册（Server Acceptance Runbook）

> 本地受控测试通过仅代表 **`LOCAL READY / SERVER ACCEPTANCE PENDING`**；必须由用户在授权窗口内提供真实凭据并按以下清单完成实机服务器验收后，方可宣布 `RELEASE READY`。

## 1. 部署漂移消除（解决用户仍看到旧审计界面的根因）

当前本地 Docker 运行容器构建于 **2026-12-03**（`atp-v2-frontend` `sha256:1187083c...` / `index-DI8oxhpZ.js`），显著落后于源码 `HEAD`。部署时须严格执行：

1. 使用目标发布 commit 重新构建 `backend` 与 `frontend` 镜像，禁止沿用缓存旧静态产物。
2. 部署后核对并记录：
   - 前端容器内 `index.html` 引用的入口 JS 哈希与本次 `vite build` 产物一致；
   - 反向代理 / CDN 清除 `index.html` 缓存（避免浏览器加载旧 bundle）；
   - 访问 `/admin/audit-logs` 自动跳转 `/admin/overview` 并提示审计界面已下线，侧栏无「审计日志」菜单；
   - 访问 `/workspace/test-plans` 自动跳转 `/workspace/test-cases` 并提示测试计划已下线，侧栏无「测试计划」菜单。

## 2. 数据库迁移前快照、备份与升级步骤

1. **只读导出历史测试计划快照与校验和**（不修改数据库）：
   ```bash
   python3 scripts/export_legacy_test_plans.py \
     --database-url "$PROD_DATABASE_URL" \
     --output backups/pre_bwc_test_plans_$(date +%Y%m%d_%H%M%S).json \
     --mapping-preview
   ```
2. **数据库逻辑备份**：
   ```bash
   pg_dump -Fc "$PROD_DATABASE_URL" -f backups/pre_bwc_$(date +%Y%m%d_%H%M%S).dump
   ```
3. **执行迁移并核对单 head**：
   ```bash
   cd backend && alembic upgrade head && alembic current
   # 预期输出：add_business_workflow_closure (head)
   ```
4. **迁移后对账**：再次运行 `scripts/export_legacy_test_plans.py`，比对 `counts` 与 3 组 `checksums`（`test_plans_sha256`、`test_plan_items_sha256`、`historical_runs_sha256`）与迁移前 100% 一致；核查历史计划运行记录在「执行记录」中只读可查。

## 3. 真实外部依赖与业务闭环验收项（需用户授权与真实凭据）

| 序号 | 服务器实测项目 | 预期验收标准 | 当前状态 |
| --- | --- | --- | --- |
| S01 | 真实 Chat / Embedding / Rerank 模型供应商 | 寒暄消息 0 次 Embedding/Rerank 调用；真实业务提问命中授权知识库并返回带来源引用；空交集角色严格拒绝不回退全库 | PENDING |
| S02 | 真实 Codeup Git 凭据与分支同步 | 既有加密凭据解密正常，拉取分支与 Commit SHA 正常，复制流水线为草稿时不泄漏 Webhook 密钥 | PENDING |
| S03 | 真实定时 CI 调度与 3+ 条流水线隔离 | 启用定时的流水线按 IANA 时区准时触发且无重复调度；归档后不再触发；历史运行与既有 Allure 2 报告 URL 访问无损 | PENDING |
| S04 | 真实飞书 Webhook 卡片投递与汇总对账 | 流水线完成推送飞书卡片；卡片总数/通过率与 Allure 2 报告和平台 `TestRun` 汇总口径一致 | PENDING |
| S05 | 平台管理后台权限与可测量运行健康 | 非平台管理员访问 `/api/v1/admin/platform-dashboard` 返回 `403`；管理员可见真实 Worker 心跳、Scheduler TTL、队列深度与 Redis/DB 探针 | PENDING |
| S06 | 跨浏览器实机抽检（Chromium / Firefox / WebKit） | 三大引擎在 1024px–1920px 与浅/深色主题下关键主流程无样式错位与控制台报错 | PENDING |
