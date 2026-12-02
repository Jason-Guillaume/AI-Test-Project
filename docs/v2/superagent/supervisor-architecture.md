# Supervisor 与可选 Planner 编排架构契约

## 本轮整改

模型协调路径使用团队模型和结构化提案。同步入口仍可使用，工作台通过独立 POST SSE 接收渐进回复。控制提案绑定任务、会话、消息、计划版本和十五分钟有效期。

`auto` 先保存路由再决定是否调用 Planner。回答和澄清不创建 Worker。单角色委派不调用强规划模型。多步规划在请求返回后继续。计划变更使用独立提案，确认后不改写已完成节点。

## 1. 职责分层（严禁在对话请求内串行硬跑重任务）

| 角色 | 默认模型策略 | 职责范围 | 禁用行为 |
| --- | --- | --- | --- |
| **Supervisor** | 快速低延迟模型（`fast_chat` 路由标签） | 统一对话入口：直接回答简单问题、识别用户意图与目标资产、核验 `PageContext`、决定直聊/单 Worker 执行/调用 Planner、在后台任务运行期间持续响应追问/补充上下文/触发修订计划、汇总汇报最终产物 | 禁止阻塞主对话等待耗时 Worker 完成；禁止未经计划校验直接派发写操作 |
| **Planner（按需调用）** | 强推理模型（`reasoning` 路由标签） | 仅在跨领域依赖、多步分析生成或用户选择 `plan_first` 模式时调用；产出严格符合 `StructuredTaskPlan` Pydantic Schema 的版本化 DAG | 禁止输出可执行脚本/代码片段作为计划；禁止隐式越权赋予工具 |

## 2. 三种任务入口模式与自动路由规则

1. **`direct`（直聊问答）**：知识查询、概念解答、状态询问 → 不创建后台多 Worker 任务，直接由 Supervisor 在会话内流式返回（仍支持只读上下文与知识库引用）。
2. **`execute`（自动执行，默认）**：Supervisor 根据请求复杂度自动分流：
   - 简单问答 → 直接回复；
   - 单领域任务 → 直接生成 1~2 节点轻量计划并派发；
   - 跨领域复杂任务（如“结合接口+需求+知识库+历史用例生成边界/幂等/权限用例并审核”）→ 调用 Planner 生成多分支并发 DAG。
3. **`plan_first`（先规划确认）**：强制生成 Plan v1 并挂起在 `waiting_input (plan_confirm)`，等待人工确认或编辑节点后再启动调度。

## 3. 结构化计划 Schema 与强校验门禁（`PlanValidator`）

每个计划版本 `SuperAgentPlanRevision` 必须通过确定性校验器后方可入队：

```json
{
  "goal": "为订单接口补齐幂等、权限、异常与边界测试用例",
  "nodes": [
    {
      "node_key": "api_analysis",
      "title": "接口契约分析",
      "node_type": "worker",
      "role_template": "api_analyst",
      "depends_on": [],
      "inputs": {"api_ids": [12], "focus": ["idempotency", "auth", "boundary"]},
      "output_schema": "api_analysis_report",
      "tool_scope": ["get_api_definition", "search_knowledge"],
      "skill_slugs": ["api-testing"],
      "mcp_ids": [],
      "token_budget": 16000,
      "timeout_seconds": 180,
      "requires_confirmation": false,
      "produces_artifact_type": null
    }
  ],
  "edges": [{"source": "api_analysis", "target": "case_synthesis"}],
  "confirmation_points": ["artifact_review"],
  "budget": {"max_concurrency": 3, "token_budget": 120000, "cost_budget_usd": 5.0, "max_rework_rounds": 2}
}
```

### 3.1 强制拦截规则（全部返回结构化 `PLAN_VALIDATION_FAILED`）
1. **无环校验**：Kahn 拓扑排序检测任意环路直接拒绝。
2. **引用有效性**：`edges` 起终点与 `depends_on` 必须全部存在于 `nodes` 且无重复 `node_key`；节点总数不超过 Team `max_nodes`。
3. **角色模板白名单**：仅允许实例化已授权单层角色模板，严禁递归生成子 Worker 节点。
4. **权限与工具边界**：每个节点声明的 `tool_scope` 必须是对应角色模板允许集合 ∩ 当前用户项目角色可执行集合的子集；禁止未授权写/执行动作。
5. **非代码计划红线**：拒绝任何节点将可执行 Python/Shell 代码塞入计划指令字段（检测 `exec(`、`eval(`、`subprocess`、`#!/`、`os.system` 等模式）。
6. **版本不可原地篡改**：已开始或已完成的节点不可原地改写；调整未启动节点或新增只读分析分支必须先校验下游影响面并生成 `version_no + 1` 的新计划版本，保留已完成且未受影响的产出。
