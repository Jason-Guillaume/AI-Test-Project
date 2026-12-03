# SuperAgent 产品可用性与执行闭环 — 开源复用与依赖台账

> **核验日期**：2026-12-03  
> **核验范围**：本轮仅复用仓库已有合规开源底座，未引入任何新外部框架或禁止依赖（严禁 `langgraph*`、`jiwer`、`funasr` 及 AGPL/GPL/Commons Clause 源码）。

## 1. 后端核心复用清单（实测已安装版本）

| 组件 | 实测版本 | 许可证 | 复用位置与职责 | 合规说明 |
| --- | --- | --- | --- | --- |
| `fastapi` | `0.141.1` | MIT | `backend/app/modules/agents/conversation_router.py`、`superagent_router.py` | 统一 REST + SSE 流式对话与任务事件流 |
| `sqlalchemy` | `2.0.54` | MIT | `closure_models.py`、`budget_ledger.py`、`artifact_service.py` | `SELECT ... FOR UPDATE` 短事务行锁、保存点提交、PostgreSQL 咨询锁 |
| `pydantic` | `2.14.0` | MIT | `plan_validator.py`、`intent_router.py`、`conversation_router.py` | 类型化请求契约、版本化复合 DAG 变更校验 |
| `pydantic-ai-slim` | `2.77.0` | MIT | `role_runtime.py`、`worker_model.py`、`worker_continuation.py` | 唯一 Agent 运行时；复用原生 `DeferredToolRequests`、`DeferredToolResults`、`ToolApproved`、`ToolDenied`、`ModelMessagesTypeAdapter` 实现 F2 同历史续跑 |
| `rq` | `3.0.1` | BSD-2-Clause | `durable_planning.py`、`review_recovery.py`、`workspace_dispatch.py` | F1 持久化自动规划作业与孤儿评审屏障的队列投递与跨进程恢复 |
| `redis` | `5.3.1` | MIT | `budget_ledger.py`、`durable_planning.py` | F4 跨项目/组织/供应商/模型分布式并发租约（Lua 原子 ZSET 窗口） |
| `alembic` | `1.20.0` | MIT | `backend/alembic/versions/add_superagent_usability_and_closure_tables.py` | 单一 head 增量迁移，已验证空库初始化与 upgrade/downgrade/re-upgrade |
| `mcp` | `2.3.0` | MIT | `mcp_manager.py`、`toolset_builder.py` | F2 结合项目白名单与本地逐工具策略管控外部 MCP 工具 |
| `pytest` | `9.1.1` | MIT | `backend/tests/test_superagent_*.py` | F0–F5 契约与全量回归测试 |

## 2. 前端核心复用清单（实测已安装版本）

| 组件 | 声明/安装版本 | 许可证 | 复用位置与职责 | 合规说明 |
| --- | --- | --- | --- | --- |
| `react` | `^18.3.1` | MIT | 全工作区共享会话层与三入口组件 | 统一状态生命周期与项目隔离 |
| `antd` | `^5.21.6` | MIT | `ConversationComposer.tsx`、`ConversationSidebar.tsx`、`SuperAgentPanel.tsx`、`DomainDraftEditors.tsx` | 原生设计 Token、浅/深色主题、可访问表单与确认弹窗 |
| `@ant-design/x` | `1.5.0` | MIT | `AgentConversation.tsx` | 气泡对话列表组件复用 |
| `@xyflow/react` | `^13.0.3` | MIT | `TaskPlanDagView.tsx`、`ScenarioDraftEditor.tsx` | 任务 DAG 计划图与 F5 业务场景拓扑编辑器（替代原始 JSON 文本框） |
| `@tanstack/react-query` | `^5.59.16` | MIT | `useConversationSession.ts`、`TaskComposerPage.tsx`、`AgentWorkbenchPage.tsx`、`SuperAgentPanel.tsx` | 统一缓存失效、跨入口同步与错误重试 |
| `react-router-dom` | `^7.18.6` | MIT | 保留全部既有路由与任务深链接，零破坏性变更 | 支持 `?tab=...&artifactId=...` 书签恢复 |
| `@monaco-editor/react` | `^4.7.0` | MIT | `CodeEditor.tsx`、`ArtifactRegistry.tsx` | 脚本产物编辑与差异审阅 |
| `@playwright/test` | `^1.64.0` | Apache-2.0 | `frontend/e2e/superagent-usability.spec.ts` | F6 浏览器端到端验收、窄屏与双主题截图 |

## 3. 交互参考（仅作概念参考，未复制任何代码）

- **assistant-ui / OpenHands**：仅参考「对话为主界面、右侧执行工作区按需折叠、进度摘要内嵌对话流、详细诊断收纳至独立页签」的产品交互模式，全部前端代码均基于本仓现有 Ant Design 5 + `@xyflow/react` + TanStack Query 体系原创实现。
- **内置设计线框图**：已按要求导出至 `docs/v2/superagent/ux-reference/{01-chat-home.png,02-collaboration.png,03-context-assistant.png}`，作为交互目标参考，中文 UI 严格遵循本仓自然中文文案规范。
