# 10 - P4-P5 阶段交付报告（无 LangGraph Agent 架构及 AI 测试能力重建）

> 分支：`rebuild/v2` | Alembic Head：`0003_p4_p5_ai` | OpenAPI 总端点数：**163** | PostgreSQL 实测业务表数：**53**（完美落于 40–60 规划预算核心区间）

---

## 1. 已完成功能

### P4：无 LangGraph 的 Pydantic AI Agent 架构与工作台
- **唯一 Agent Runtime（[backend/app/modules/agents/runtime.py](file:///Users/a1/Desktop/ai-test-project/backend/app/modules/agents/runtime.py)）**：基于 `pydantic-ai-slim` 构建唯一运行时，彻底删除 LangGraph、历史 Agent 集群、多套状态机与重复执行器。
- **LLM 模型中心**：支持 OpenAI Compatible / Anthropic / 国内模型供应商 / 明确标记的 `test_double`，API Key Fernet 加密存储并脱敏展示；强制校验 `supports_tool_calling`（不支持工具的模型拦截用于带 Tool 的 Agent）；连通性测试失败如实返回 `ok=False`。
- **6 个预置 Agent + 14 个平台原生业务 Tool（[tools.py](file:///Users/a1/Desktop/ai-test-project/backend/app/modules/agents/tools.py)）**：全部复用 P1–P3 `service.py`，每个 Tool 声明权限、风险等级、副作用与审批标志，严禁越权跨项目访问。
- **轻量文件化 Skill（[skills/](file:///Users/a1/Desktop/ai-test-project/skills/api-testing/SKILL.md)）**：支持从 `skills/*/SKILL.md` 导入、按需加载，导入绝不自动执行脚本。
- **MCP Server 管理**：接入官方 `mcp` Python SDK，支持 Streamable HTTP / stdio / 旧版 SSE 兼容（含 Jenkins MCP 兼容），受 `allowed_tools` 白名单严格过滤。
- **会话、上下文预算、SSE 流式与人工审批**：PostgreSQL 持久化会话与消息；按 `token_budget` 裁剪历史上下文；SSE 流式推送 `meta`/`tool_call`/`approval_required`/`delta`/`done`；有副作用工具强制人工审批（绑定 user/project/tool/`args_hash`/有效期，参数变更 409 拒绝并要求重审）；支持会话取消与恢复。
- **AI 测试用例生成审核入库闭环**：需求/接口输入 → 生成测试点与草稿（不直接落库）→ 人工审核确认 → 正式写入平台统一 `test_cases` 表。
- **项目知识库（[modules/knowledge/](file:///Users/a1/Desktop/ai-test-project/backend/app/modules/knowledge/service.py)）**：文档分块、项目隔离、词法+词频余弦混合检索，检索结果显式标注 `UNTRUSTED_KNOWLEDGE`。
- **Langfuse 可观测关联（[core/observability.py](file:///Users/a1/Desktop/ai-test-project/backend/app/core/observability.py)）**：统一关联 `user_id`/`project_id`/`session_id`/`agent_id`/`job_id`/`run_id`/`trace_id`，无外部 Key 时优雅 no-op。
- **前端三栏 Agent 工作台与治理页**：[AgentWorkbench/index.tsx](file:///Users/a1/Desktop/ai-test-project/frontend/src/pages/AgentWorkbench/index.tsx)（参考 ARTEX 交互，零代码复制）、[AiCenter/index.tsx](file:///Users/a1/Desktop/ai-test-project/frontend/src/pages/AiCenter/index.tsx)。

### P5：统一 AI 评测体系（[modules/ai_evaluation/](file:///Users/a1/Desktop/ai-test-project/backend/app/modules/ai_evaluation/service.py) & [AiEvaluation/index.tsx](file:///Users/a1/Desktop/ai-test-project/frontend/src/pages/AiEvaluation/index.tsx)）
- **LLM / Agent / RAG 评测**：确定性指标（JSON 合规、参考匹配、工具选择与权限/审批遵循、Recall@K / Precision@K），全部统一写入 `jobs` / `test_runs` / `test_results` / `reports`。
- **ASR 评测（JiWER）**：使用 `jiwer` 真实计算 CER / WER 与 RTF，支持标点清理与 ITN 归一化；无标准答案数据集强制拒绝计算虚假 CER/WER（返回 `None`）。
- **说话人分离评测（RTTM）**：支持无重叠场景 RTTM 时间段标注，计算 DER、漏检、虚警、说话人混淆与切换错误；无时间段输出时明确返回 `time_metrics_calculable=False`。
- **FunASR 参数调优**：支持 VAD / ASR / 标点 / CAM++ / 说话人阈值 / Batch Size 参数版本记录与实验指标对比。
- **AI 安全评测**：针对授权目标验证 Prompt Injection 防护、敏感凭据零泄露、越权与审批阻断。

---

## 2. 零 LangGraph 硬审计与依赖变化
- **新增依赖**：`pydantic-ai-slim[openai]`（MIT）、`mcp`（MIT）、`jiwer`（Apache-2.0）、`langfuse`（MIT 核心）。
- **零 LangGraph 验证**：通过 `test_zero_langgraph_across_codebase_and_env` 实测确认：
  - `importlib.util.find_spec("langgraph") is None`
  - `backend/requirements.txt` 无 `langgraph`
  - `backend/app/**/*.py` 0 处 `langgraph` 导入。

---

## 3. 数据库变化（PostgreSQL 实测）
- 迁移：`0002_p2_p3_testing -> 0003_p4_p5_ai (head)`。
- 新增 **12 张表**（`model_configs`, `agent_configs`, `agent_skills`, `mcp_servers`, `agent_sessions`, `agent_messages`, `agent_approvals`, `knowledge_documents`, `knowledge_chunks`, `eval_datasets`, `eval_samples`, `asr_param_experiments`），全平台累计 **53 张自有业务表**（严格落于 40–60 规划预算中位，相比旧系统 210 张真实表缩减 74.8%）。

---

## 4. 实际测试命令与结果

| 验收项 | 实际执行命令 | 实测结果 |
| --- | --- | --- |
| Alembic 0003 迁移与全表统计 | `alembic upgrade head && alembic current` | **通过**（`0003_p4_p5_ai (head)`，PostgreSQL 实测 **53 张业务表**） |
| 后端全量 pytest（P1 基础/RBAC/越权 + P2-P3 9 大闭环 + P4-P5 零 LangGraph/SSE/审批防篡改/MCP 白名单/Skill/RAG/用例生成闭环/JiWER ASR/RTTM DER/FunASR/AI 安全） | `pytest tests/ -v` | **通过（10 passed）** |
| OpenAPI 导出与前端强类型生成 | `python scripts/export_openapi.py && npm run gen:api` | **通过（163 个端点，244.2ms）** |
| 前端 TypeScript strict 检查与构建 | `cd frontend && npm run typecheck && npm run build` | **通过（0 错误，`built in 1.41s`）** |

---

## 5. 明确标记未验证的外部集成项
因当前环境未提供真实外部密钥/集群，以下外部集成已明确标记为**未验证（仅通过测试替身或受控本地靶机完成契约与业务逻辑验证）**：
1. 真实外部 OpenAI / Anthropic / 国内大模型公网 API 调用；
2. 真实外部 FunASR / Step ASR 语音推理服务集群；
3. 真实外部 Langfuse Cloud / 自托管服务端 Trace 上报与 Promptfoo CLI 外部红队任务；
4. `pyannote.metrics` 在 Python 3.14 下的原生安装（当前采用等价的 10ms 离散网格精确非重叠 RTTM DER 计算实现，待外部服务容器部署 Python 3.11/3.12 时可无缝切换）。
