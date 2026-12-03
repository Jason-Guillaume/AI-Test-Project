# SuperAgent 产品可用性与执行闭环 — 实施进度台账

- **工作分支**：`feature/v2-superagent-usability-closure`（基于 `rebuild/v2 @ 94d3a76` 创建）
- **范围严守**：本轮严格未改动定时 CI 调度、Codeup 检出、Runner 配置、Allure 发布、飞书通知、凭据管理 UI 及独立审计日志页面；所有既有 CI 与治理回归保持 100% 绿色。
- **当前发布状态**：**`LOCAL READY / EXTERNAL VALIDATION PENDING`**（全部本地工程门禁、后端 93 项回归、真实 Docker OCI 隔离探测与 Playwright 3 条端到端旅程已通过；外部真实多模型供应商与外部真实 MCP Server 验收待项目负责人在授权环境执行）。

## 阶段实施总览

| 工作流 / 阶段 | 交付状态 | 关键实现与代码锚点 |
| --- | --- | --- |
| **F0 权限前置幂等、服务端风险策略与持久化澄清** | 已完成 | `idempotency_policy.py`、`intent_router.py`、`plan_change_ops.py`、`task_setup.py`、`closure_models.py`：先鉴权后查询作用域化幂等键（actor + operation + fingerprint），服务端策略独立裁决风险且绝不伪造 `confirmed_by`，澄清进入持久化 `waiting_input` 并在同任务续跑，支持版本化复合 DAG 变更。 |
| **F1 持久化 Planner 与 Reviewer 屏障** | 已完成 | `durable_planning.py`、`review_recovery.py`、`review_barrier.py`、`event_store.py`：Auto 规划落盘为 `superagent_plan` 持久化 Job/RQ（含输入快照、租约与 `correlation_id`），支持过期租约回收与防重复物化；`review_pending` 具备孤儿巡检与原子释放；事件信封同步投影 `JobEvent`。 |
| **F2 Worker 延迟审批同历史续跑与 MCP 策略** | 已完成 | `worker_continuation.py`、`worker_model.py`、`toolset_builder.py`、`task_planner.py`：挂起时 Fernet 加密持久化 Pydantic AI `ModelMessage` 历史与精确参数，批准（`ToolApproved`）与拒绝（`ToolDenied`）均沿原历史续跑并防重放；MCP 结合白名单与本地逐工具风险策略，不轻信外部 `readOnlyHint`。 |
| **F3 真实 OCI 容器脚本隔离** | 已完成并实机验证 | `script_isolation.py`、`script_runner.py`：基于不可变摘要镜像（`image@sha256:...`）、非 root（`65534:65534`）、`--read-only`、`--cap-drop=ALL`、`--network=none`、PIDs/CPU/内存/tmpfs 配额与超时强杀清理；未配置时维持 `SCRIPT_SANDBOX_UNAVAILABLE`。 |
| **F4 真实保守预算预留与分布式并发租约** | 已完成 | `budget_ledger.py`、`role_runtime.py`、`closure_models.py`：按输入估算、输出上限与价目表原子短事务预留并约束 `max_tokens`；区分 `provider` / `estimated` / `uncertain` 用量；严格成本约束下未知单价 fail-closed；Redis Lua ZSET 实现组织/项目/供应商/模型四级并发租约与超时回收。 |
| **F5 产物身份锁定、两阶段脚本写入与实用编辑器** | 已完成 | `artifact_identity.py`、`artifact_service.py`、`file_intent_manager.py`、`DomainDraftEditors.tsx`、`ScenarioDraftEditor.tsx`：跨修订保留稳定 `item_id` 映射并默认锁定已入库条目（需显式「提出更新提案」）；多文件/脚本发布具备两阶段意向与异常补偿；React Flow 业务场景、接口、Web 步骤、Mock、数据模板与缺陷/报告全部去 JSON 文本框化。 |
| **01 对话优先首页** | 已完成 | `TaskComposerPage.tsx`、`ConversationWelcomeHero.tsx`、`ConversationSidebar.tsx`、`ConversationComposer.tsx`、`conversation_router.py`、`conversation_service.py`：单主输入框默认自动路由、IME 安全回车、渐进式高级设置浮层、模板不静默覆盖未发送草稿、普通问答零执行任务污染。 |
| **02 可折叠三栏协作工作台** | 已完成 | `AgentWorkbenchPage.tsx`、`SupervisorChatPane.tsx`、`WorkbenchRightPane.tsx`：左栏支持「任务 / 对话」切换，右栏仅在有计划/Worker/草稿时自动展开且支持折叠；诊断页签收纳 Trace 与用量；暂停/取消具备显式确认弹窗；停止本轮回复与取消后台任务严格分离。 |
| **03 持久上下文助手** | 已完成 | `SuperAgentPanel.tsx`、`FriendlyContextBar.tsx`、`PlatformLayout.tsx`：在全部 `/workspace/ai*` 路由内自动隐藏，业务页默认收起并支持 `Alt+A` / `Cmd+Shift+K` 呼出与拖拽调宽；展示友好中文上下文名与钉选范围变更确认；同统一会话服务多轮对话且不强制跳转页面；切换项目严格隔离。 |
| **F6 本地门禁、OCI 实测与 Playwright 验收** | 已完成 | `quality_gate.py` 10/10 全绿（93 passed）、Docker OCI 4 项对抗探针 + 3s 超时强杀清理通过、Playwright 3 条端到端旅程通过并采集 6 张实景截图。 |

## 分阶段提交记录

1. `2ed34a0` — `feat(superagent): 完成 F0-F5 后端安全授权、持久化规划与评审、延迟审批续跑、OCI 隔离、预算账本、统一会话接口及迁移`
2. `c72c7d4` — `feat(superagent-ux): 重构对话优先首页、可折叠三栏工作台、持久上下文助手与实用领域草稿编辑器`
3. `8125ff2` — `test(superagent): 补齐 91 表治理基线、Alembic 闭环模型导入与 Playwright 可用性端到端验收`
4. 后续提交 — 补齐 `docs/v2/superagent/agent-usability/` 交付文档集
