# SuperAgent V2 整改发现

审查基线为 `5c2777694d1384efa9dc6058d261d5fc76c9b7d6`。表中的路径对应基线源文件，并列出当前改动及可验证入口。

| 缺陷 | 基线位置 | 当前改动 | 验证 |
| --- | --- | --- | --- |
| 直聊和任务聊天拼接固定回复 | `task_planner.py` 的直聊和状态回复函数 | `supervisor_service.py` 用配置模型完成对话，`supervisor_stream.py` 独立输出、停止和落库 | 两种模型响应、历史传递、SSE 首片和提案防重 |
| 关键词匹配默认计划 | `task_planner.py` 的 `_build_default_nodes` | Planner 输出有向图，复用 `plan_validator.py`，归一化边和前置节点 | 三种目标的不同 DAG，重复环路输出被拒绝 |
| Worker 仅看到资产数量和截断输入 | `worker_executor.py` 和 `worker_helpers.py` | `worker_model.py` 加载资产、前置产物、Skill 内容和有权限的业务只读工具 | 受控收到真实接口响应定义与项目知识切片 |
| 用例固定状态码、脚本固定成功、报告凭空补执行记录 | `worker_helpers.py` 与 `artifact_committers.py` | 结构化草稿直接落库，报告依赖已有执行记录，脚本必须包含行为断言 | 201 和 204 分别保留，脚本真实 HTTP 测试 |
| 守护线程承接正式任务 | `dag_scheduler.py` | `workspace_dispatch.py` 以持久 Job 租约交给现有 RQ 队列 | 同一试次只执行一次，已丢失的投递续接 |
| 编辑脚本与提交使用不同字段 | `ArtifactRegistry.tsx` 与 `artifact_committers.py` | Monaco 修改选中脚本条目的 `code`，提交读同一字段 | 断言脚本内容落盘和实际执行结果 |
| 外部模型和 MCP 请求未复用 HTTP 目的地校验 | `model_probe.py` 与 `mcp_manager.py` | 使用现有 DNS 校验与 IP 固定传输 | 局部允许本机夹具的 HTTP 回归覆盖真实连接 |

相关验收证据见 [整改测试记录](remediation-test-results.md)。
