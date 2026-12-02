# 动态 Worker 运行时与独立 Reviewer 复审契约

## 本轮整改

正式 Worker 由实际模型生成结构化草稿，按节点授权加载项目资产与只读工具。工作台 Worker 使用现有 RQ 队列。副作用执行和 MCP 调用需要独立的授权续跑验收。

## 1. 一层动态 Worker 实例化原则

- 严禁因为拆分新子任务就往 `agent_configs` 表写入临时持久化 Agent 配置。
- 平台维护固定的**角色模板集合**（复用预置与用户已配置的 `AgentConfig`），调度器为每个计划节点动态创建一条任务作用域的 `SuperAgentWorkerRun` 实例（绑定唯一 `worker_run_id` 与子 `Job`）。
- **单层约束**：Worker 运行时工具集显式排除任何“派生子 Worker / 修改计划”工具，从机制上杜绝递归派生。

## 2. 预置角色模板目录

| `role_template` | 适用职责 | 默认输出产物类型 | 模型路由标签 | 默认工具权限 |
| --- | --- | --- | --- | --- |
| `requirement_analyst` | 需求文档拆解、业务规则与覆盖缺口识别 | `requirement` | `reasoning` | 只读查询 + 知识库 |
| `test_point_designer` | 测试点拆解与覆盖矩阵分析 | `test_point` | `reasoning` | 只读查询 + 知识库 |
| `case_designer` | 结构化测试用例生成、去重、补齐与失败纠偏 | `test_case` | `reasoning` | 只读查询 + 草稿生成 |
| `api_analyst` | 接口契约、边界、权限、幂等与依赖分析 | `api_definition` / `api_request` | `reasoning` | 接口只读 + 契约分析 |
| `api_automator` | 接口调试建议、断言与自动化脚本草稿 | `script` / `api_request` | `coding` | 接口调试（需审批/草稿） |
| `web_automator` | 页面对象定位器、步骤与 Playwright 失败诊断 | `web_step` | `coding` | Web 只读 + 证据分析 |
| `script_engineer` | 多文件自动化脚本编写、局部重构与 Diff | `script` | `coding` | 文件只读 + 草稿差异 |
| `scenario_architect` | 多接口业务场景编排、变量提取与异常分支 | `scenario_flow` | `reasoning` | 接口/场景只读 + 草稿 |
| `security_analyst` | 授权范围内安全用例、发现解释与风险说明 | `markdown` / `defect` | `reasoning` | 安全只读（严禁未批主动扫描） |
| `data_engineer` | 数据模板规则、造数方案与清理策略 | `data_template` | `coding` | 数据工厂只读 + 预览 |
| `mock_engineer` | 动态 Mock 规则与故障注入建议 | `mock_rule` | `coding` | Mock 只读 + 草稿 |
| `rag_researcher` | 授权项目知识库混合检索与带引用规则提炼 | `markdown` | `fast_chat` | 仅限 `search_knowledge` |
| `defect_analyst` | 失败日志聚类、根因归因与缺陷草稿 | `defect` | `reasoning` | 运行/日志/缺陷只读 |
| `report_summarizer` | 基于真实测试运行的报告摘要与风险评估 | `report` | `fast_chat` | 运行/报告只读 |
| `pipeline_engineer` | 本地受控流水线 DAG 配置建议与失败分析 | `pipeline` | `coding` | 本地项目/流水线只读 |

## 3. Worker 实例运行契约

每个 `SuperAgentWorkerRun` 具备独立、可追踪的运行边界：
- **输入隔离**：只接收自身 `input_json`、前置依赖节点的已验证结构化输出摘要、以及服务端鉴权脱敏后的项目上下文片段，绝不泄露无关会话历史。
- **工具与技能绑定**：仅装配该节点白名单内的 Platform Tools、Skills、授权 MCP 工具与授权 Knowledge Base。
- **预算与超时**：独立继承节点 `token_budget`、`timeout_seconds`、`max_retries`，同时扣减父任务总预算。
- **人工介入挂起**：遇到缺失关键业务规则时发出 `human.input.required`（持久化 `SuperAgentHumanRequest`）；遇到高风险写/执行动作时经 Pydantic AI `DeferredToolRequests` 发出 `approval.required`。二者均只阻塞当前 Worker 及其下游依赖节点，不影响无关并行分支。
- **诚实可观测**：仅记录实际发生的模型调用、真实耗时、工具调用计数、真实或明确标记为估算的 Token 与成本，绝不伪造进度百分比或臆造隐藏思维链。

## 4. 独立 Reviewer 与返修熔断

1. **双阶段复审**：
   - **确定性规则校验**：Schema 完整性、项目内既有资产重复度（相似度 >= 0.85 标注）、必填前置/步骤/断言/预期结果缺失检查、脚本语法 AST 检查（Python `ast.parse`）、冲突与越权引用检查；
   - **独立模型复审**：使用与生产 Worker 解耦的可配置 `reviewer` 模型对覆盖率、边界/幂等/权限/异常场景完备性、业务规则一致性打分并给出结构化修改意见。
2. **返修上限与人工终审**：
   - Reviewer 判定 `needs_rework` 且 `task.rework_count < team.max_rework_rounds`（默认 `2`）时，仅重试受影响的生成 Worker 并递增 `rework_count`；
   - 达到上限或复审通过后，一律以**结构化草稿产物**进入人工审核队列（`artifact_review`），保留人类最终编辑、局部采纳与签字入库权。
