# SuperAgent 产品可用性与执行闭环 — 验收报告与迁移矩阵

> **验收结论**：**`LOCAL READY / EXTERNAL VALIDATION PENDING`**  
> **验收时间**：2026-12-03（分支 `feature/v2-superagent-usability-closure`）

## 1. 验收门禁结果总表

| 门禁类别 | 状态 | 实测命令与结果摘要 |
| --- | --- | --- |
| **全量本地质量门禁** | **PASS (10/10)** | `python3 scripts/quality_gate.py`：Ruff、Import Linter (3/3)、前后端循环依赖 (15/145)、命名/行数/函数长度、语法、禁用依赖、OpenAPI 契约、前端 TS/ESLint/单测、Alembic 空库初始化与升降级、后端全量回归 **93 passed**。 |
| **F0–F5 专项后端契约** | **PASS (21/21)** | `test_superagent_auth_routing_and_conversations.py`、`test_superagent_durable_and_continuation.py`、`test_superagent_sandbox_budget_and_artifacts.py`、`test_superagent_readiness.py` 全通过（受控 `FunctionModel` / `test_double` 明确标注）。 |
| **F3 真实 OCI 隔离** | **PASS** | 基于本机 Docker 29.8.2 与不可变摘要镜像 `ai-test-project-backend@sha256:142496681d4b0bea47a4d7631fdf012a208fee0c7b047ca77e02ac6ee04c114b` 实测：`uid=65534`、只读根与工作区拒绝写入、`--network=none` 断网、无 `/var/run/docker.sock`（**4 passed in 0.08s**）；30s 挂起脚本 3s 超时强杀 `exit=124`、`LEFTOVER_CONTAINERS=0`。 |
| **Playwright 浏览器验收** | **PASS (3/3)** | `npx playwright test e2e/superagent-usability.spec.ts`：**3 passed (32.0s)**，零 `pageerror`，覆盖 1024/1440/1920px 零横向溢出、浅/深色主题、模板草稿防覆盖确认、零任务污染问答、刷新恢复、跨项目隔离、可折叠右栏与草稿编辑器。 |
| **既有 CI 回归保护** | **PASS** | `test_scheduled_ci_git_and_allure.py`、定时调度、Git 检出、Allure 发布与飞书通知全部纳入全量 93 passed，无任何非 Agent 范围改动。 |
| **外部真实模型与真实 MCP** | **PENDING (外部环境待验)** | 本机 `backend/.env` 未配置外部商业 LLM API Key 与外部 MCP Server，按交付准则诚实保留 `EXTERNAL VALIDATION PENDING`，交由项目负责人在授权服务器执行最终外部联调。 |

## 2. 路由与 API 迁移矩阵

### 2.1 前端路由兼容矩阵（零断链）

| 路由 | 原用途 | 本轮演进 | 兼容性保障 |
| --- | --- | --- | --- |
| `/workspace/ai/new` | 表单前置任务发起页 | 对话优先 AI 首页（左栏历史对话 + 中栏自然问答 + 右栏按需展开任务工作区） | 保留原路径书签，侧栏导航标签更名为「AI 对话」 |
| `/workspace/ai/workbench` | 三栏任务工作台 | 可折叠/可缩放三栏协作工作台（左栏支持「任务 / 对话」切换，右栏仅存在计划/Worker/草稿时自动展开） | 100% 兼容 |
| `/workspace/ai/workbench/:taskId` | 任务深链接（含 `?tab=&artifactId=`） | 完整保留任务详情、事件流、计划修订与产物审核，新增「诊断」页签收纳 Trace | 100% 兼容 |
| `/workspace/agent-workbench` | 历史别名路由 | 保持指向 `AgentWorkbenchPage` | 100% 兼容 |
| `/workspace/ai/tasks` | 我的任务 | 默认按 `execution_only=true` 过滤，普通问答不再污染执行任务列表 | 100% 兼容 |
| `/workspace/ai/inbox` | 待处理事项 | 统一承接 `plan_confirm`、`missing_input`、`risk_approval`、`artifact_review` | 100% 兼容 |
| 业务页面（`/workspace/test-cases` 等） | 每次发送均 `createTask` 并强跳的旧侧栏 | 共享持久上下文助手（默认收起、`Alt+A` 呼出、友好上下文名、钉选范围变更确认、不强制跳转） | 在 `/workspace/ai*` 路由自动隐藏消除冗余 |

### 2.2 后端 API 变更矩阵（已同步 `frontend/openapi.json` 与 `src/api/schema.d.ts`）

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/v1/projects/{project_id}/superagent/conversations` | 按项目与用户隔离分页/搜索/归档筛选持久对话列表，附带运行中 Worker 数与待处理数 |
| `POST /api/v1/projects/{project_id}/superagent/conversations` | 创建持久会话（支持初始 `page_context` / `pinned_context`） |
| `GET /api/v1/projects/{project_id}/superagent/conversations/{session_id}` | 获取持久会话详情、时间线消息、关联任务及 `has_active_chat_model` 就绪状态 |
| `PATCH /api/v1/projects/{project_id}/superagent/conversations/{session_id}` | 乐观锁（`expected_revision`）更新标题、归档/恢复状态与钉选上下文 |
| `POST /api/v1/projects/{project_id}/superagent/conversations/{session_id}/messages/stream` | 统一 SSE 流式对话（`token` / `task_created` / `done` / `error`），普通问答零任务落库，需执行时原地绑定任务 |
| `GET /api/v1/projects/{project_id}/superagent/tasks?execution_only=true` | 新增 `execution_only` 查询参数区分执行任务与纯对话记录 |

## 3. 实机验收截图与设计参考对比

- 设计目标线框图（仅作交互参考，已导出）：
  - `docs/v2/superagent/ux-reference/01-chat-home.png`
  - `docs/v2/superagent/ux-reference/02-collaboration.png`
  - `docs/v2/superagent/ux-reference/03-context-assistant.png`
- 本轮真实运行截图（Playwright 实机采集，中文 UI）：
  - `docs/v2/superagent/agent-usability/screenshots/chat-home-light-1440.png` — 对话优先首页（1440px 浅色）
  - `docs/v2/superagent/agent-usability/screenshots/chat-conversation-dark-1440.png` — 持久多轮对话（1440px 深色）
  - `docs/v2/superagent/agent-usability/screenshots/context-assistant-1440.png` — 测试用例业务页 + 持久上下文助手（1440px）
  - `docs/v2/superagent/agent-usability/screenshots/workbench-collaboration-1440.png` — 三栏协作工作台执行监控与计划摘要（1440px）
  - `docs/v2/superagent/agent-usability/screenshots/workbench-draft-editor-1440.png` — 独立 Reviewer 审查报告与结构化草稿编辑器（1440px）
  - `docs/v2/superagent/agent-usability/screenshots/workbench-narrow-1024.png` — 1024px 窄屏工作台零横向溢出
- **设计偏差说明**：
  1. 文案全面采用自然中文（线框图英文仅用于需求简报）；
  2. 左侧保留现有平台统一业务导航菜单结构，未改动任何非 Agent 模块的菜单分组与路径；
  3. 协作工作台右栏在常规 4 个页签（`执行监控 / 计划 / 草稿 / 上下文`）之外增加独立 `诊断` 页签收纳原始事件流、工具审计与 Token 明细，兼顾日常清爽与排障完整。

## 4. 关键命令实测输出摘要

```text
$ python3 scripts/quality_gate.py
[PASS] 1. Ruff 静态检查与复杂度 — All checks passed!
[PASS] 2. Import Linter 架构边界 — Contracts: 3 kept, 0 broken.
[PASS] 3. 前后端循环依赖检查 — 后端模块 15 个，前端节点 145 个
[PASS] 4. 命名、行数、函数长度与豁免校验 — 全部通过
[PASS] 5. 语法与失效导入检查 — 全部通过
[PASS] 6. 禁止依赖与许可证台账 — 全部通过
[PASS] 7. 前后端 OpenAPI 契约一致性 — 完全一致
[PASS] 8. 前端 TS/ESLint/单测 — 全部通过
[PASS] 9. Alembic 升降级与空库初始化 — 单一 head、空库初始化与 upgrade/downgrade/re-upgrade 全通过
[PASS] 10. 后端 pytest 全量回归 — 93 passed, 1 warning in 315.19s (0:05:15)
全部 10 项本地工程质量门禁全部通过！

$ npx playwright test e2e/superagent-usability.spec.ts --reporter=list
  ✓ 1 对话优先首页、零任务污染追问、任务过渡、窄屏与双主题验收
  ✓ 2 业务页持久上下文助手、友好上下文名称、刷新恢复与跨项目隔离
  ✓ 3 三栏协作工作台：可折叠右栏、诊断页签与结构化草稿编辑入库
  3 passed (32.0s)

$ Docker OCI 边界与超时强杀实测
  OCI_CAPABILITY: os_proven=True, network_denied=True
  OCI_BOUNDARY_RESULT: exit=0, 4 passed in 0.08s
  OCI_TIMEOUT_RESULT: exit=124, timed_out=True, duration_ms=3254
  LEFTOVER_CONTAINERS=0
```
