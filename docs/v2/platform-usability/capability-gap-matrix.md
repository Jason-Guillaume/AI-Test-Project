# AI-Test V2 全站路由与功能能力缺口矩阵（U0 盘点基线）

> **基线提交**：`feature/rag-ecosystem-integration @ 702551f98e3722e78aea4f1142ce28f0167d9db2`  
> **工作分支**：`feature/platform-usability-completeness`  
> **状态图例**：
> - `CONFIRMED_SOURCE`：经前后端源码逐行核验确认的缺口或缺陷
> - `REPRODUCED_BROWSER`：在隔离测试库与真实 Chromium 浏览器中复现并留存改造前截图
> - `SUSPECTED`：需进一步交互或压测核验的潜在风险
> - `NOT_APPLICABLE`：按架构约束或产品边界有意不支持，不列为缺陷

---

## 1. 核心问题总览（对应任务书 F01–F07）

| 编号 | 优先级 | 证据状态 | 确认事实与源码锚点 | 计划修复阶段 | 验收用例 |
| --- | --- | --- | --- | --- | --- |
| **F01** | P0 数据完整性 | `REPRODUCED_BROWSER` | 接口导入 `ApiImportRequest.conflict_strategy` 默认 `overwrite` 且无预览指纹校验，`preview_import` 忽略 `skip` 策略（`backend/app/modules/api_testing/schemas.py:121`、`import_service.py:45-101`）；前端用例导入仍调用旧接口 `/import-excel`，强制 `create_new` 造成重复且隐藏失败行明细（`TestAssetsPage.tsx:129-144`、`routers/cases.py:120-137`）。 | U2 | UX-01 / UX-02 |
| **F02** | P0 数据完整性 | `CONFIRMED_SOURCE` | 用例导出 `_build_export_rows` 仅拼接 `steps[].action` 丢弃单步 `expected`/`data_ref`（`export_service.py:58`），导入 `parse_steps` 误将整条 `expected_result` 按行切分回填为单步预期（`import_parser_service.py:92-104`）；XMind 往返会重复拼接根主题路径；导出无范围过滤且包含已归档用例。 | U2 | UX-03 |
| **F03** | P1 数据可达性 | `CONFIRMED_SOURCE` | 接口目录、测试用例、缺陷列表、回收站、用户/组织/项目均写死 `page: 1, page_size: 100`；测试报告与计划执行记录写死 `page_size: 50`；回收站归档用例在前端 `.filter()` 过滤前 100 条导致漏数；场景接口选择器与上下文选择器分别截断于 100 / 40 条。 | U3 | UX-04 |
| **F04** | P1 产品可用性 | `REPRODUCED_BROWSER` | 接口导入仅支持纯文本粘贴无拖拽/文件选择（`ApiTestingPage.tsx:231-245`）；用例上传控件声明 `accept=".xlsx,.xls"` 但后端拒绝 `.xls`（`import_parser_service.py:107-117`）且无模板下载、Sheet 选择与预览映射。 | U2 | UX-01 / UX-02 |
| **F05** | P1 业务闭环 | `REPRODUCED_BROWSER` | 业务场景画布仅提供「另存为新场景」无原地保存/版本锁/删除/撤销重做（`ScenariosPage.tsx:163-172`、`scenariosApi.ts:7-14`）；需求与测试点面板仅支持新增无编辑/删除/检索/用例关联，且在 `/workspace/requirements` 与用例页标签页重复挂载。 | U4 | UX-05 |
| **F06** | P1 需求移除 | `REPRODUCED_BROWSER` | 管理后台侧边栏、路由 `/admin/audit-logs`、`AdminOverviewPage` 的 `recent_audits` 列表仍暴露独立审计日志产品功能；底层 `audit_logs` 表与 159 处 `record_audit` 调用须保留用于内部安全留痕。 | U1 | UX-07 |
| **F07** | P1 核验闭环 | `CONFIRMED_SOURCE` | Mock（缺编辑/删除）、数据工厂（缺模板编辑删除与数据池查看导出）、Web UI（缺页面对象/登录态编辑删除与 JSON 文件拖拽上传）、安全测试（缺编辑删除、`check_types` 选择与转缺陷）、脚本空间（缺脏标签拦截、文件上传下载与目录新建）、流水线（缺站内快捷凭据/通知配置）、管理后台（缺组织/用户/环境/凭据/目标/模型/MCP 编辑）均存在真实断链。 | U4 / U5 / U6 | UX-05 / UX-06 / UX-10 |

---

## 2. 工作台路由与能力缺口矩阵（`/workspace/*`）

| 路由 | 角色要求 | 关联后端端点 | 现有实现 | 缺失或误导行为 | 状态 | 优先级 | 计划修复 | 对应 E2E |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `/workspace/overview` | `viewer+` | `GET /projects/{id}/overview`, `GET /test-runs` | 统计卡片、通过率/缺陷趋势 ECharts、最近执行 | 快捷入口指向旧别名 `/workspace/test-assets`、`/workspace/agent-workbench` 导致侧边栏高亮丢失；最近执行行不可下钻 | `CONFIRMED_SOURCE` | P2 | U4 统一跳转至规范路径并支持下钻 | UX-09 |
| `/workspace/requirements` | `viewer+`（写 `tester+`） | `GET/POST/PATCH/DELETE /test-requirements`, `/test-points` | 需求服务端分页、新增需求与测试点 | 缺少搜索筛选、编辑、归档/删除、测试点编辑删除、用例关联追溯；与用例页标签页重复 | `CONFIRMED_SOURCE` | P1 | U4 补全需求与测试点全生命周期，用例页改为跳转入口 | UX-05 |
| `/workspace/test-cases` | `viewer+`（写 `tester+`） | `/test-cases*`, `/test-suites*` | 拖拽步骤编辑器、修订对比、批量审批/归档 | 分页写死前 100 条；套树扁平无嵌套维护；旧接口导入无预览/映射/模板；导出丢单步预期且无范围选择；抽屉无脏数据守卫与 409 冲突恢复 | `REPRODUCED_BROWSER` | P0 | U2/U3/U4 全面升级 | UX-02 / UX-03 / UX-04 / UX-05 |
| `/workspace/test-plans` | `viewer+`（写 `tester+`） | `/test-plans*`, `/test-suites*`, `/reports/import-junit` | 计划/套件创建与执行、JUnit 导入、结果抽屉 | 执行记录截断前 50 条；计划/套件缺编辑归档；执行缺少环境选择器；JUnit 存在双接口分叉 | `CONFIRMED_SOURCE` | P1 | U2/U3/U4 接入服务端分页、环境选择、统一 JUnit 上传 | UX-04 / UX-05 |
| `/workspace/api-management` | `viewer+`（写 `tester+`） | `/api-collections*`, `/apis*` | 仅包一层 `<ApiTestingPage />` | 与接口测试职责重叠；缺目录树计数、目录重命名/删除、接口删除/复制/移动、集合导出 | `CONFIRMED_SOURCE` | P1 | U2/U3/U4 聚焦资产目录治理与批量维护 | UX-01 / UX-04 / UX-05 |
| `/workspace/api-testing` | `viewer+`（写 `tester+`） | `/apis*`, `/apis/import*`, `/apis/{id}/debug` | Monaco 编辑、单接口调试、复制 cURL | 导入仅纯文本且默认覆盖；列表写死前 100 条且后端内存分页；修改方法/路径强制先保存才可调试；Query/Header/Auth 全为手写 JSON；缺响应头与历史回放 | `REPRODUCED_BROWSER` | P0 | U2/U3/U5 拖拽预览导入、可视化 KV/Auth/Body 与草稿直发 | UX-01 / UX-04 / UX-05 |
| `/workspace/scenarios` | `viewer+`（写 `tester+`） | `/scenarios*` | React Flow 画布、环检测、节点配置 | 无原地保存（仅另存为）、无版本锁与历史、无删除、无撤销重做、DAG 线性顺序校验误报、API 选择器截断前 100 条、缺执行环境与节点态高亮 | `REPRODUCED_BROWSER` | P1 | U3/U4 补全保存/另存为/删除/版本/撤销重做/远程 API 搜索 | UX-04 / UX-05 |
| `/workspace/defects` | `viewer+`（写 `tester+`） | `/defects*`, `/defect-shares*` | 缺陷列表、状态切换、评论、批量删除、导出、外部分享 | 列表截断前 100 条；抽屉改状态后下拉值不刷新；无法编辑缺陷字段；分享写死 72h 且无复制兜底；缺失外部反馈审核回写界面；导出无范围筛选 | `CONFIRMED_SOURCE` | P1 | U3/U4 服务端分页、全字段编辑、分享弹窗与审核回写闭环 | UX-04 / UX-05 |
| `/workspace/knowledge` | `viewer+`（写 `tester+`） | `/knowledge/*` | RAG 配置、探针、代际重建、混合检索对比、批量维护 | 文档上传单文件无拖拽队列；缺单文档删除按钮与文档内容编辑；文档列表未分页 | `CONFIRMED_SOURCE` | P1 | U2/U4 接入统一拖拽队列与补齐文档维护 | UX-10 |
| `/workspace/data-factory` | `viewer+`（写 `tester+`） | `/data-templates*`, `/data-pools*` | Faker 预览、模板创建、数据池生成与清理 | 缺模板编辑/复制/删除；缺数据池记录预览与导出 | `CONFIRMED_SOURCE` | P1 | U4 补齐模板 CRUD 与数据池预览导出 | UX-05 |
| `/workspace/mocking` | `viewer+`（写 `tester+`） | `/mock-rules*`, `/mock-logs` | 规则新增、启停、试跑抽屉、日志查看 | 缺规则编辑、克隆与删除；缺日志筛选与清空 | `CONFIRMED_SOURCE` | P1 | U4 补齐规则 CRUD 与日志维护 | UX-05 |
| `/workspace/web-testing` | `viewer+`（写 `tester+`） | `/web-pages*`, `/web-auth-profiles*`, `/web-tests/execute` | 页面对象创建、登录态 JSON 粘贴、步骤编辑器与执行 | 缺页面对象/登录态编辑与删除；登录态无 `.json` 拖拽上传 | `CONFIRMED_SOURCE` | P1 | U2/U4 接入文件上传并补齐 CRUD | UX-05 |
| `/workspace/scripts` | `viewer+`（写 `tester+`） | `/local-projects/{id}/files*` | 多标签 Monaco、全文搜、修订对比与回滚、受控运行 | 关闭脏标签无提示；缺文件上传/下载、新建目录与执行环境选择 | `CONFIRMED_SOURCE` | P1 | U2/U4 补齐上传下载、新建目录、脏守卫与环境选择 | UX-05 |
| `/workspace/security-testing` | `viewer+`（写 `tester+`） | `/security-scans*`, `/security-findings*` | 扫描配置、触发执行、发现项研判 | 缺扫描配置编辑/删除、检查类型（`check_types`）多选与发现项转缺陷 | `CONFIRMED_SOURCE` | P1 | U4 补齐 CRUD、检查类型配置与转缺陷闭环 | UX-05 / UX-06 |
| `/workspace/pipelines` | `viewer+`（写 `tester+`） | `/local-projects`, `/git-repositories`, `/pipelines*`, `/notification-channels*` | 本地项目、Git 仓库、DAG/YAML、定时调度、Allure 与飞书投递 | 需跳去管理后台配置 Git 凭据与通知渠道；缺站内快捷创建/测试/绑定 | `CONFIRMED_SOURCE` | P1 | U5 在不改动运行时前提下补齐站内凭据与通知一站式弹窗 | UX-10 |
| `/workspace/reports` | `viewer+`（写 `tester+`） | `/reports*`, `/allure-reports*` | 趋势图、Allure 在线/ZIP、公开分享 | 列表截断前 50 条；缺类型/关键词筛选与分享吊销管理；在线查看每次新造 72h 令牌 | `CONFIRMED_SOURCE` | P1 | U3/U4 服务端分页、筛选与分享管理 | UX-04 / UX-10 |
| `/workspace/execution-records` | `viewer+` | `/test-runs*` | 已实现服务端分页（`page_size: 20`）与结果抽屉 | 缺少运行类型筛选与用例标题展示 | `CONFIRMED_SOURCE` | P2 | U3/U4 补齐筛选与用例标题列 | UX-04 |
| `/workspace/recycle-bin` | `tester+`（彻底清理 `owner+`） | `/recycle-bin*`, `/test-cases` | 软删恢复（含冲突策略）、清理审批流 | 列表截断前 100 条；归档用例前端二次过滤导致项目用例超 100 条时归档记录不可见 | `CONFIRMED_SOURCE` | P1 | U3 服务端 `archived_only` 过滤与完整分页 | UX-04 / UX-06 |
| `/workspace/settings` | `owner+` | `/projects/{id}/{members,environments,credentials,targets}` | 成员/环境/凭据/授权目标创建与删除 | 缺环境编辑、凭据编辑轮换与完整类型、授权目标编辑与主动扫描切换 | `CONFIRMED_SOURCE` | P1 | U4 补齐项目治理编辑能力 | UX-05 / UX-06 |
| `/workspace/ai/*` | `viewer+` | `/superagent/*` | 对话、协作工作台、我的任务、待处理审批收件箱 | 列表/任务硬编码 `limit: 100` / `page_size: 50`；上下文选择器截断于 40 条 | `CONFIRMED_SOURCE` | P2 | U3/U6 补齐分页/搜索保护与不回归验证 | UX-10 |

---

## 3. 管理后台路由与能力缺口矩阵（`/admin/*`）

| 路由 | 角色要求 | 关联后端端点 | 现有实现 | 缺失或误导行为 | 状态 | 优先级 | 计划修复 | 对应 E2E |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `/admin/overview` | `admin` | `GET /dashboard/overview`, `/readyz` | 3 项指标 + `recent_audits` 列表 | 仍展示产品面审计列表 | `REPRODUCED_BROWSER` | P1 | U1 移除 `recent_audits`，替换为真实健康探针/组织项目与任务运行指标 | UX-07 |
| `/admin/audit-logs` | `admin` | `GET /audit-logs` | 独立审计日志页（截断前 100 条） | 用户明确要求移除独立审计日志产品功能 | `REPRODUCED_BROWSER` | P1 | U1 移除菜单与页面，旧深链重定向至 `/admin/overview` 并提示，保留内部审计表与写入 | UX-07 |
| `/admin/users` | `admin` | `GET/POST/PATCH /users` | 创建、启停、管理员切换、改密 | 列表截断前 100 条；缺编辑邮箱与姓名 | `CONFIRMED_SOURCE` | P1 | U3/U4 服务端分页与资料编辑 | UX-04 / UX-05 |
| `/admin/organizations` | `admin` | `GET/POST/PATCH/DELETE /organizations` | 创建、删除、成员抽屉 | 列表截断前 100 条；前端未接入已有的 `updateOrganization`；成员用户选择器截断前 100 人 | `CONFIRMED_SOURCE` | P1 | U3/U4 服务端分页、组织编辑与远程用户搜索 | UX-04 / UX-05 |
| `/admin/projects` & `/admin/projects/:section` | `admin` | `/projects*` | 项目全生命周期与治理分区 | 列表截断前 100 条；环境/凭据/目标缺编辑 | `CONFIRMED_SOURCE` | P1 | U3/U4 服务端分页与编辑闭环 | UX-04 / UX-05 |
| `/admin/permissions` | `admin` | `/api-tokens*` | API Token 创建/吊销与权限矩阵 | 吊销缺错误处理；权限说明与项目设置页不一致 | `CONFIRMED_SOURCE` | P2 | U4/U6 统一提示与错误处理 | UX-06 |
| `/admin/models` & `/admin/mcp` | `admin` | `/models*`, `/mcp-servers*` | 模型新增/探针/启停；MCP 新增/发现/启停 | 缺模型编辑与删除、MCP 编辑与删除 | `CONFIRMED_SOURCE` | P1 | U4 补齐编辑与删除 | UX-05 / UX-10 |
| `/admin/teams`, `agents`, `skills`, `tools`, `settings` | `admin` | `/teams*`, `/agents*`, `/skills*`, `/tools*`, `/healthz`, `/readyz` | 已具备核心 CRUD / 调试 / 健康探针 | 按 U7 做回归验证，保持既有契约与 RAG 模型绑定不退化 | `NOT_APPLICABLE` | P2 | U7 回归覆盖 | UX-10 |

---

## 4. 明确排除项与架构红线（`NOT_APPLICABLE`）

1. **不做独立 URL 远程抓取导入作为发布阻塞项**：按任务书约定默认延期，避免在未配置目标白名单场景引入 SSRF 风险（若未来启用须复用 `GuardedTransport`）。
2. **不新增第二套执行引擎、向量库、Mock 运行时或外部 CI**：所有增强严格复用现有 FastAPI、SQLAlchemy 2.x、PostgreSQL/pgvector、RQ、Pydantic AI 与本地流水线 Runner。
3. **不改动已运行的线上/开发服务与已发布 Alembic 历史迁移**：所有本地验证仅在独立 `testplatform_v2_test` 数据库与临时端口上执行。
4. **不将本地控桩 RAG 基准冒充真实线上模型验收**：36 条真实商业模型/Docling Serve 基准继续保留为 `SERVER ACCEPTANCE PENDING`。
5. **不开放无限制硬删除执行报告与审计底表**：受保护执行记录、软删审批流及 `audit_logs` 安全留痕保持受控策略。

---

## 5. U0 改造前基线截图清单（`docs/v2/platform-usability/screenshots/`）

- `before-admin-overview-audit.png`：管理概览页仍展示「最近审计日志」与侧边栏「审计日志」菜单（F06 实证）
- `before-audit-logs-page.png`：`/admin/audit-logs` 独立审计日志页面仍可直接访问（F06 实证）
- `before-api-import-text-only.png`：接口测试页导入弹窗仅为纯文本粘贴，无拖拽上传、预览与冲突策略选择（F01/F04 实证）
- `before-test-cases-page.png`：测试用例页无模板下载、无预览导入与范围导出控制，套件树扁平（F01/F02/F04 实证）
- `before-scenarios-save-as-only.png`：业务场景画布仅提供「另存为新场景」，无原地保存与版本管理（F05 实证）
