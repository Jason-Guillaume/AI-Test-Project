# 人工介入、风险审批与统一 Inbox 契约（Human-in-the-Loop）

## 1. 四类持久化人工介入请求（`superagent_human_requests`）

| `request_type` | 触发场景 | 展示必填信息 | 阻塞范围 | 可执行动作 |
| --- | --- | --- | --- | --- |
| `plan_confirm` | `plan_first` 模式或运行中修订计划待确认 | 目标、计划版本号、节点与依赖图、并发/预算限制、受影响分支 | 仅阻断待确认的新计划启动 | 批准计划、编辑未启动节点生成新版本、拒绝 |
| `missing_input` | Worker 缺少关键业务规则/参数（如“重复提交幂等窗口时长”） | 请求 Worker 名称、问题描述、受阻塞节点与**继续运行的独立分支清单**、结构化输入项 | **仅阻塞当前 Worker 及下游依赖节点；其他独立分支与 Supervisor 对话持续运行** | 提交补充信息并恢复分支、退回计划修订 |
| `risk_approval` | Worker 触发高风险写/执行工具（联动 `agent_approvals` + Pydantic AI `DeferredToolRequests`） | 请求 Worker、目标对象、目标环境（如 `TEST`）、脱敏后完整参数、影响面说明、风险等级、绑定的 `args_hash` 与 `scope_version` | 仅阻塞发起该调用的 Worker 及下游 | 批准一次（绑定原参数哈希与版本）、拒绝（回传原因给 Worker/Supervisor） |
| `artifact_review` | Worker 产出并经 Reviewer 复审完成的结构化草稿 | 产物类型、草稿批次与修订号、Reviewer 检查结论与差异摘要 | 不阻断其他任务；不自动覆盖正式业务数据 | 打开共享编辑器修改、查看 Diff、局部或批量批准并幂等入库、退回返修 |

## 2. 安全防重放与一致性约束

1. **行锁防并发重放**：审批/决策端点统一使用 `SELECT ... FROM agent_approvals WHERE id = :id FOR UPDATE`（以及 `superagent_human_requests FOR UPDATE`），确保同一请求最多被消费一次；重复提交返回 `409 APPROVAL_ALREADY_CONSUMED`。
2. **参数哈希与版本绑定**：高风险审批严格校验 `args_hash == sha256(canonical_json(actual_args))` 且 `scope_version` 未过期；若参数或计划版本发生变更，旧审批自动置为 `superseded`，必须重新发起确认。
3. **多延迟工具调用完整恢复**：修复原有 `approval_service.py` 仅恢复单个 `tool_call_id` 的缺陷；当单轮产生多个延迟工具调用时，待同批次全部决策齐备后统一打包 `DeferredToolResults` 恢复，同步审批亦须正确更新会话状态。
4. **跨刷新与跨重启持久化**：所有待处理事项落库 PostgreSQL，用户切换路由、刷新浏览器或后端重启后仍可在顶栏 Inbox 徽标、`/workspace/ai/inbox` 页面或任务工作台对话流中筛选、搜索、接管编辑并回到原任务或资产页。
