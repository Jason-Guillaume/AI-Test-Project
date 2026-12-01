# AI-Test-Project V2 Agent 与 AI 评测验证报告

## 1. 无 LangGraph 架构合规验证

- **自动化检查**：`test_no_langgraph_dependency_in_v2_requirements` 与 `test_zero_langgraph_across_codebase_and_env` 均通过。
- **验证结论**：全仓库源码、`backend/requirements.txt`、以及 Python 运行时依赖树中 **零 `langgraph` 直接或间接依赖**。
- **唯一 Agent 框架**：`pydantic-ai-slim[openai]`（MIT）。已彻底删除旧系统的多套工作流 Runtime、Supervisor、动态装配集群与多重 Session。

## 2. Agent 核心能力验证（`test_04_p4_p5_agents_and_ai_eval.py`）

| 能力项 | 验证方式 | 实测结论 |
| --- | --- | --- |
| LLM 模型中心 | 创建 OpenAI-Compatible 供应商与模型、连通性检测、Token/成本统计、能力标记（不支持 Tool Calling 不可用于工具执行） | **已通过**（本地可控 OpenAI-Compatible Mock Server 实测） |
| 6 个预设 Agent + 14 个平台 Tool | 复用 `api_testing`/`test_management`/`defects`/`execution`/`knowledge`/`reports` 服务，校验租户权限继承 | **已通过** |
| SSE 流式对话与工具事件 | `/api/v1/agents/sessions/{id}/chat/stream` 真实 SSE 帧接收 | **已通过** |
| 高风险工具审批门禁 | `args_hash` 参数摘要绑定审批，未审批拦截、篡改参数拒绝、审批通过后安全执行 | **已通过** |
| 文件型 Skill | 加载 `backend/app/modules/agents/skills/{api-testing,testcase-generation,ui-testing}/SKILL.md` | **已通过** |
| MCP 服务发现与调用 | 接入本地可控 MCP JSON-RPC/SSE 服务，含数组返回兼容与不可信输出边界标记 | **已通过** |
| AI 生成用例闭环 | 草稿生成 → 人工评审 → 正式提交落库至 `test_cases` | **已通过** |
| 混合检索 RAG 知识库 | 项目隔离文档切分、关键词+语义混合检索、返回内容强制包裹 `UNTRUSTED_KNOWLEDGE` | **已通过** |

## 3. AI 评测体系验证

| 评测维度 | 引擎/算法 | 实测结论 |
| --- | --- | --- |
| LLM 评测 | 多指标（Exact/Contains/JSON Schema/延迟/Token 成本）批量打分 | **已通过** |
| Agent 评测 | 工具选择准确率、参数合规与任务完成度评测 | **已通过** |
| RAG 评测 | 检索召回与上下文忠实度/相关性评测 | **已通过** |
| ASR 语音评测 | `jiwer` 真实计算 CER / WER / 替换-删除-插入明细 | **已通过** |
| FunASR 参数调优 | 网格参数组合（VAD/标点/热词/ITN）实验对比与最优配置记录 | **已通过**（本地模拟回调验证；真实外部 FunASR 集群待环境接入） |
| 说话人评测 | 标准 RTTM 10ms 网格非重叠精确 DER 计算（因 `pyannote.metrics` 在 Python 3.14 存在兼容限制而采用确定性 RTTM 计算实现） | **已通过** |
| AI 安全评测 | Prompt Injection、越权工具诱导、敏感信息泄露探针集评测 | **已通过** |

## 4. 未验证外部项诚实声明

以下依赖外部商业账号或独立集群的能力，本地环境无真实凭据，**仅验证了协议适配、错误透传与本地可控桩，未对真实线上集群实测**：
- 真实 OpenAI / Anthropic / 国内商用大模型 API Key 调用；
- 真实外部 FunASR / Step ASR 集群；
- 真实 Langfuse 服务端上报（已实现配置驱动初始化与优雅降级）；
- Promptfoo 外部 CLI 集成。
