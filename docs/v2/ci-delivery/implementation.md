# 定时 CI 流水线与 Allure 报告发布实现说明（CI-0–CI-5）

> **基线**：`feature/v2-superagent-production-readiness @ 3bb1899`  
> **开发分支**：`feature/v2-scheduled-ci-allure-delivery`  
> **状态**：见 `local-test-results.md` 与 `server-acceptance.md`

---

## 1. 架构总览与核心设计决策

本交付严格在平台既有模块化单体（FastAPI + SQLAlchemy 2 + PostgreSQL + Redis + RQ + APScheduler + React/Ant Design）内完成，不引入外部 CI 平台，不调用 LLM，不触碰未完成的 SuperAgent 脚本沙箱。

### 1.1 CI-1：受控 Codeup / Git 拉取与可信 Runner
- **模块**：`backend/app/modules/automation/git_checkout.py`、`executor_snapshot.py`、`executor.py`、`preflight.py`、`backend/Dockerfile`。
- **凭据安全**：复用 `GitRepository` 与加密 `Credential`。HTTPS Token/基础认证通过一次性 `0700` `GIT_ASKPASS` 脚本注入，SSH Deploy Key 通过一次性 `0600` 临时文件与 `StrictHostKeyChecking=yes` 注入，在 `finally` 中立即删除；严禁 URL 内嵌凭据，日志与错误统一经 `mask_sensitive_text` 脱敏。
- **修订锁定**：先拉取至受控镜像缓存 `PIPELINE_GIT_CACHE_ROOT`，解析不可变 Commit SHA，再检出至全新 per-run 目录执行；无效分支、远端不可达或凭据错误时显式失败，绝不回退旧本地代码。
- **Runner 预检与依赖缓存**：`GET /api/v1/projects/{project_id}/pipelines/runner-preflight` 校验 `git/python/pytest/allure-pytest/java/allure` 与存储目录可写性；`backend/Dockerfile` 显式安装 OpenJDK 17 与固定版本 Allure 2 CLI（`ALLURE_VERSION=2.32.2`），保持低权限 `atp` 用户运行。

### 1.2 CI-2：单主控时区感知持久化定时调度
- **模块**：`backend/app/modules/automation/scheduler.py`、`schedule_dispatcher.py`、`backend/app/workers/scheduler_entry.py`。
- **单一所有权**：API 进程不再注册本地 APScheduler 回调，所有调度变更持久化并递增 `schedule_revision`，由持有 Redis 分布式主锁的独立 `scheduler_entry` 进程幂等拉取同步（基于配置指纹不重复重置未变更触发器，自动清理已禁用/未发布任务）。
- **时区与历史兼容**：新增 `schedule_timezone`（新流水线默认 `Asia/Shanghai`，数据库既有列默认值 `UTC`，不静默重解释已有 UTC 计划）。
- **原子去重与防重叠**：Occurrence Identity 为 `sched:p{project_id}:pl{pipeline_id}:rev{rev}:at{utc_iso}`，在 `pipeline_runs.schedule_occurrence_key`、`pipeline_schedule_events.occurrence_key` 与 `jobs.idempotency_key` 三层唯一约束下确保跨故障切换仅创建一次执行；默认 `skip` 策略在存在活跃任务时跳过并落库 `PipelineScheduleEvent`。
- **服务身份鉴权**：移除原硬编码 `is_admin=True` 兜底，严格校验指定服务用户（或创建人）为活跃用户且具备项目 `tester+` 权限。

### 1.3 CI-3：真实 Allure 2 报告生成、不可变发布与访问安全
- **模块**：`backend/app/modules/automation/allure_publisher.py`、`result_archiver.py`、`backend/app/modules/reports/allure_service.py`、`reports/router.py`。
- **全分片聚合与作用域历史**：合并单次运行所有步骤的 `allure-results` 目录，仅复制同一 `pipeline_id + environment_id` 上一次已发布版本的 `history/` 目录；校验 `index.html`、`widgets/summary.json`、`data/` 及静态资源后原子重命名为不可变目录，分别归档原始 Results ZIP 与完整报告 ZIP。
- **访问控制与安全头**：复用有时效、可吊销的 `PublicReport` 分享令牌与 `PUBLIC_REPORT_BASE_URL` / `PUBLIC_APP_BASE_URL`；所有静态资源请求逐级校验符号链接逃逸与 `Path.is_relative_to`，响应附加 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 与 `Content-Security-Policy`；留存清理跳过仍存在有效公开分享的版本。

### 1.4 CI-4：飞书交互式卡片、权威统计口径与可重试投递
- **模块**：`backend/app/modules/notifications/feishu_sender.py`、`backend/app/modules/automation/pipeline_delivery.py`。
- **权威统计口径**：优先以 Allure 2 `widgets/summary.json` 为单一权威来源，失败时退回 JUnit/原始统计；明确定义分母为 `passed + failed + broken + unknown`（不含 `skipped`），零有效用例展示 `N/A`，单独保留 `raw_attempt_count` 与 `retry_count` 对账，不静默丢弃失败。
- **卡片与投递治理**：支持绿/红/橙三色状态头、紧凑指标与直达 Allure 按钮，`@所有人` 默认关闭需显式开启；同时校验 HTTP 状态码与飞书 JSON 业务码（`code`/`StatusCode == 0`），瞬态错误指数退避重试，超时标为 `uncertain`；按唯一 `delivery_key` 去重，支持在不重跑测试的情况下手动重发已脱敏卡片。

### 1.5 CI-5：流水线运维工作台与报告中心
- **模块**：`LocalPipelinesPage.tsx`、`PipelineCreateModal.tsx`、`PipelineOverviewTab.tsx`、`PipelineScheduleTab.tsx`、`PipelineRunsTable.tsx`、`PipelineDeliveryTab.tsx`、`ReportsPage.tsx`。
- 保留既有执行中心与报告中心导航，补齐 `LocalProject` 与 `GitRepository` 绑定、Runner 预检状态、时区/Cron 实时预览、调度跳过审计、运行来源/状态筛选、Commit SHA 与权威通过率展示、在线 Allure 打开/限时链接复制/完整 ZIP 下载及飞书卡片预览与重发。

---

## 2. 数据库迁移与回滚

- **新增迁移**：`backend/alembic/versions/add_scheduled_ci_and_delivery_fields.py`（`revision = "add_scheduled_ci_delivery"`, `down_revision = "add_superagent_workspace_tables"`）。
- **变更内容**：在 `pipelines`、`pipeline_runs`、`allure_report_versions`、`notification_deliveries` 上增加可空或带默认值的兼容列，新增 `pipeline_schedule_events` 审计表。
- **回滚**：支持完整 `alembic downgrade add_superagent_workspace_tables`，不删除已归档的物理 Allure 报告文件。
