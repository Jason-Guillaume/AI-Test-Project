# 服务器端验收交接清单（Server Handoff）

> 本文档列出所有**必须由运维/发布负责人在目标验收服务器环境中独立完成**的验证项。本轮本地修复严禁且未对任何远程服务器执行部署、数据库迁移、密钥轮换或合并 `main` 操作。

## 1. 升级前密钥与环境配置（强制阻断项）

1. **外部密钥配置**：在服务器受控环境变量/密钥管理服务中注入：
   - `ENCRYPTION_KEY`：32 字节 URL-safe Base64 Fernet 主密钥（严禁存入数据库或 Git 仓库）；
   - `ENCRYPTION_KEY_ID`：当前密钥版本标识（例如 `prod-k1`）；
   - `ENCRYPTION_PREVIOUS_KEYS`（仅密钥轮换窗口期配置，逗号分隔旧密钥）。
2. **密钥轮换演练**：在预发/验收环境验证替换 `ENCRYPTION_KEY` 并将旧密钥移入 `ENCRYPTION_PREVIOUS_KEYS` 后，既有未完成加密快照可正常解密并可调用 `rotate_snapshot_key` 重加密。
3. **备份与迁移**：
   - 备份当前服务器 PostgreSQL 数据库并验证备份文件可恢复；
   - 执行 `alembic upgrade head`，确认单 HEAD 升级至 `harden_execution_security` 且零报错。

## 2. 历史遗留明文清单干跑盘点与审批清理流程（D0）

升级上线后，**严禁未经负责人审批直接批量篡改历史表**，按以下步骤操作：

1. 使用项目管理员账号调用只读干跑接口：
   ```http
   GET /api/v1/projects/{project_id}/case-runs/legacy-manifest-inventory
   ```
2. 检查返回的 `legacy_manifest_v1_run_ids`、`suspected_unredacted_run_ids`、`suspected_unredacted_job_ids`（接口只读且绝不回显明文）：
   - 若疑似清单非空：先撤销或限制关联历史报告的公开分享令牌；
   - 梳理关联的项目凭据、环境变量与 API Token，形成轮换名单并由项目负责人书面审批后执行轮换；
   - 经负责人书面批准后，在维护窗口基于离线受控脱敏脚本清理历史 `test_runs.summary_json` 与 `jobs.payload` 中的遗留明文，并留存审计记录。

## 3. 真实服务器集成与跨浏览器验收项

以下项目因本地环境无外部服务器、无生产级多 Worker 集群、且本地 Playwright 缓存未安装 Firefox/WebKit 二进制，需在验收环境补齐验证并签字确认后方可放行发布：

| 验收项 | 本地状态 | 服务器验收动作 |
|---|---|---|
| **真实 Redis + 独立 RQ Worker 进程** | 本地通过进程内 Worker 与单测验证 | 在服务器拉起独立 Redis + 多进程 Worker，验证加密快照授权解密、配置围栏阻断与租约超时恢复（含 `ambiguous_unknown` 待对账流转）。 |
| **反向代理 / HTTPS / 日志采集链路** | 本地通过 `uvicorn` + `RequestIdFilter` 与 `caplog` 验证 | 在 Nginx/网关与集中日志系统（ELK/Loki）中抽检含敏感查询参数与公开分享令牌的真实请求，确认访问日志与代理日志均零明文泄漏。 |
| **Firefox & WebKit 跨浏览器回归** | **NOT TESTED**（本地 Playwright 缓存缺少 `firefox-1555` 与 `webkit-2370` 二进制） | 在带完整浏览器镜像的验收机执行 Chromium / Firefox / WebKit 三端 UI 回归，确认预览弹窗、运行抽屉、分环境裁决与报告多修订视图无兼容性问题。 |
| **生产环境二次确认与权限边界** | 本地自动化测试通过 | 使用真实普通成员（member）与只读成员（viewer）账号抽检生产环境启动拦截、跨项目凭据拒放、历史报告只读及修订权限边界。 |
| **旧版不可验证清单重跑提示** | 本地迁移矩阵与单测通过 | 在升级后的真实历史运行记录上触发 `original_manifest` 重跑，确认返回 `RERUN_RECONFIRMATION_REQUIRED` 并引导切换至 `current_version` 重新预览确认。 |
