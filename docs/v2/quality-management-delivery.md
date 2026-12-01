# 缺陷管理与测试质量闭环重构交付报告

> 分支：`refactor/quality-management`（基于 `rebuild/v2` 基线 `229d859` 创建独立 Worktree `/Users/a1/Desktop/ai-test-project-quality-management`）

## 1. 开源体系调研与合规结论

| 开源项目 | 仓库 | 许可证 | 评估与采用结论 |
| --- | --- | --- | --- |
| TestJam | `jamofer/testjam` (`c23f6767`) | MIT | **`SOURCE_REUSE`**：复用缺陷编号、活动流、公开只读报告、`defusedxml` JUnit XML 导入、站内通知与防 SSRF Webhook 模式 |
| Allure Framework | `allure-framework/allure2` | Apache-2.0 | **`SERVICE_INTEGRATION`**：接入真实 Allure Results（`*-result.json`）与真实 Allure 静态报告包（`index.html` + `widgets/`/`data/`/`app.js`），严禁伪造 HTML |
| JUnit XML (`defusedxml`) | `tiran/defusedxml` | PSF-2.0 | **`SDK_INTEGRATION`**：防 XXE 安全解析、严格格式校验与幂等导入 |
| Tesbo Test Manager | `QAbleHQ/Tesbo-Test-Manager` | Apache-2.0 | **仅产品设计参考**（Next.js/NestJS 技术栈不同，不复制源码），参考测试计划/用例/运行与缺陷双向联动 |
| Plane | `makeplane/plane` | GNU AGPL-3.0 | **禁止源码复制**，仅参考缺陷视图与状态流转体验 |
| OpenProject | `opf/openproject` | GNU GPL-3.0 | **禁止源码复制**，仅参考工作流状态机校验与审批流设计 |
| MeterSphere | `metersphere/metersphere` | GPLv3 / 商业双许可 | **禁止源码复制**，仅参考测试报告与质量闭环产品形态 |

完整台账已同步登记至 [docs/source-migration-matrix.md](../source-migration-matrix.md) 与 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)。

---

## 2. 架构重构与服务拆分

### 2.1 缺陷管理模块拆分（`backend/app/modules/defects/`）
已删除原 416 行单体 `service.py`，按业务职责拆分为：
- `state_machine.py`：服务端缺陷状态机（8 个状态、严格流转矩阵、动作映射、外部受控状态白名单）。
- `defect_service.py`：缺陷 CRUD、详情、编号、资产关联校验、显式状态机流转、批量修改、批量删除/恢复与 `DefectSoftDeleteHandler` 软删除注册契约。
- `activity_service.py`：评论、字段变更 diff 历史、附件与截图上传下载（默认标记内部附件 `is_internal=True`）。
- `io_service.py`：CSV/Excel 批量导入（行级错误明细）与 Excel 导出。
- `analytics_service.py`：缺陷多维分布（状态/严重程度/优先级/类型/负责人）与每日新建/修复/关闭趋势。
- `share_service.py`：飞书受控匿名分享（不可预测 Token、有效期、最小可见范围白名单、敏感内容脱敏、访问审计 `DefectShareAccessLog`、外部仅允许提交「已解决」或「待复测」、审核回写与撤销）。

### 2.2 统一测试报告与真实 Allure / JUnit 导入（`backend/app/modules/reports/`）
已删除旧 `service.py` 及 `automation/service.py` 中伪造 Allure HTML 的代码，拆分为：
- `report_service.py`：聚合公共 `Job`/`TestRun`/`TestResult`/`Artifact` 协议，支持手工/接口/业务场景/UI/本地流水线/安全测试报告，强制核验执行状态（**严禁将空结果、全量未执行、全量阻塞或全量取消判定为 `passed`**），并注册 `ReportSoftDeleteHandler`。
- `allure_service.py`：接收上游（Agent 02）生成的真实 Allure Results 与 Allure 静态报告归档，校验真实 Allure 结构、防 Zip Slip 路径穿越，支持受控在线查看、公开报告联看、历史版本、归档下载与磁盘清理。
- `junit_import_service.py`：`defusedxml` 防 XXE 解析、SHA-256 / 自定义 `idempotency_key` 幂等去重、根节点与用例严格校验、失败/阻塞/跳过明细转换。

### 2.3 通知管理与统一回收站
- `backend/app/modules/notifications/`：`sanitizer.py`（凭据脱敏）、`feishu_sender.py`（HMAC-SHA256 加签 + `GuardedClient` 防 SSRF，属于业务通知能力不属于外部 CI）、`notification_service.py`（站内通知、单条/批量已读、项目成员隔离、独立会话异常隔离不回滚核心业务事务）。
- `backend/app/modules/recycle_bin/`：`registry.py`（`SoftDeleteHandler` 注册契约，严禁回收站跨模块操作其他模块 ORM）、`recycle_service.py`（删除索引、按资源类型筛选、批量恢复与冲突处理 `reject`/`rename`、关联关系校验、永久删除审批流、项目权限隔离与保留期清理策略）。

---

## 3. 数据库变更提案（Alembic `0004_quality_mgmt`）

迁移文件：`backend/alembic/versions/0004_quality_mgmt_quality_management_closed_loop.py`（从 53 张表扩展至 **61 张表**，物理表与 ORM `Base.metadata` 100% 一致）：

- **新增 8 张业务表**：
  1. `defect_attachments`：缺陷附件与截图元数据表（含 `is_screenshot`、`is_internal`）。
  2. `defect_share_access_logs`：飞书匿名分享访问与操作审计表。
  3. `allure_report_versions`：真实 Allure Results 与静态报告版本表。
  4. `notifications`：站内通知表。
  5. `notification_channels`：飞书机器人业务渠道表（加密存储 Webhook 与签名密钥）。
  6. `notification_deliveries`：外部通知投递审计表。
  7. `recycle_bin_records`：统一回收站资源索引表。
  8. `recycle_purge_approvals`：永久删除审批表。
- **扩展既有表字段**：
  - `defects`：`linked_case_id`、`linked_plan_id`、`deleted_by`、`delete_source`、`delete_reason`。
  - `defect_comments`：`event_type`、`field_changes`。
  - `defect_share_batches`：`allowed_fields`、`feishu_channel_id`、`access_count`、`last_accessed_at`。
  - `test_runs`：`blocked_count`、`cancelled_count`、`unexecuted_count`、`import_idempotency_key`。
  - `reports`：`deleted_at`、`deleted_by`、`delete_source`；`public_reports`：`access_count`、`last_accessed_at`。

---

## 4. 核心 API 契约清单（前缀 `/api/v1`）

- **缺陷管理**：`GET/POST /projects/{pid}/defects`、`GET/PATCH /projects/{pid}/defects/{id}`、`POST .../transition`、`POST .../batch-update`、`POST .../batch-delete`、`POST .../batch-restore`、`GET/POST .../comments`、`GET/POST .../attachments`、`GET .../attachments/{aid}/download`、`POST .../import`、`GET .../export-excel`、`GET .../analytics`
- **飞书受控分享**：`GET/POST /projects/{pid}/defect-shares`、`GET .../defect-shares/{bid}/access-logs`、`POST .../defect-shares/{bid}/revoke`、`POST .../defect-share-items/{sid}/review`、`GET /public/defect-shares/{token}`、`POST /public/defect-shares/{token}/defects/{id}/feedback`
- **统一报告 / Allure / JUnit**：`GET /projects/{pid}/reports`、`POST .../reports/from-run`、`GET/DELETE .../reports/{id}`、`GET .../reports/trend`、`POST .../reports/{id}/share`、`POST .../report-shares/{sid}/revoke`、`POST .../reports/import-junit`、`GET .../allure-reports`、`POST .../allure-reports/upload`、`GET .../allure-reports/{vid}/view/{path}`、`GET .../allure-reports/{vid}/download`、`POST .../allure-reports/cleanup`、`GET /public/reports/{token}`、`GET /public/reports/{token}/allure/{vid}/view/{path}`
- **通知管理**：`GET /notifications`、`GET /notifications/summary`、`POST /notifications/{id}/read`、`POST /notifications/batch-read`、`GET/POST/PATCH/DELETE /projects/{pid}/notification-channels`、`POST .../test`、`GET .../notification-deliveries`
- **统一回收站**：`GET /projects/{pid}/recycle-bin`、`GET .../resource-types`、`POST .../batch-restore`、`POST .../{rid}/purge-request`、`GET .../purge-approvals`、`POST .../purge-approvals/{aid}/review`、`POST .../cleanup`

---

## 5. 实际测试结果与未完成真实联调说明

- **后端质量闭环专项与基础验收**：
  - 命令：`TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_qm_test" .venv/bin/python -m pytest tests/test_01_foundation_and_auth.py tests/test_quality_management_closed_loop.py -q`
  - 结果：**9 passed, 0 failed**（完整验证缺陷生命周期、非法状态拦截、匿名分享脱敏与撤销、权限隔离、禁止空运行假通过、伪造 Allure 拒绝、Zip Slip 防御、XXE 防御、JUnit 幂等导入、站内通知脱敏与异常不回滚、回收站批量恢复与永久删除审批）。
- **依赖边界检查**：未开发 AI 评测，未引入 LangGraph，未接入外部 CI。
- **未完成真实联调项（明确标注）**：
  - **飞书群聊机器人真实远端联调未完成**：当前环境未配置真实飞书机器人 Webhook 凭据与加签密钥，代码已实现完整加密存储、HMAC-SHA256 加签、`GuardedClient` 防 SSRF 拦截与脱敏推送；无凭据或目标拦截时如实落库 `skipped_no_credentials` / `blocked_ssrf`，**未伪造任何成功发送记录**。
