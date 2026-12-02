# 模型中心、跨厂商角色路由与成本计量契约

## 本轮整改

协作任务支持协调、规划、执行和复审四类覆盖。模型 ID 必须属于任务组织且支持结构化输出，停用的覆盖返回明确错误。实时对话记录供应商 ID 和首条可显示片段耗时。

## 1. 组织级模型治理边界

- 沿用 `model_providers` 与 `model_configs` 作为全平台唯一模型注册表，隶属**组织作用域**（平台管理员与组织管理员可维护，普通项目成员仅可按权限查询与选用已启用模型）。
- 凭据安全：所有 API Key 经 `app.core.crypto.encrypt_secret`（Fernet）加密落库，任何接口、日志、Trace、审计明细只允许暴露 `masked_api_key`（如 `sk-****1234`），严禁明文透出。
- 身份核验铁律：实际调用的模型供应商与 `model_id` 必须来源于服务端持久化配置与 HTTP 请求元数据（`provider_type`, `base_url`, `model_id`, HTTP response headers/model field），绝不以模型自述文本作为身份依据。

## 2. 八大能力标签与跨厂商角色路由

`ModelConfig.routing_tags` 标准化为以下能力标签，并允许同一任务内不同角色路由至不同厂商（例如 Supervisor 用快速 OpenAI 兼容模型、Planner/Worker 用强推理模型、Reviewer 用独立 Anthropic 模型）：

| 能力标签 | 典型角色 | 必需能力检查 |
| --- | --- | --- |
| `fast_chat` | Supervisor 直聊、意图路由、状态汇总 | `supports_streaming=True` |
| `reasoning` | Planner、需求/用例/场景/安全/缺陷分析 Worker | `supports_structured_output=True` |
| `coding` | 脚本工程、API/Web 自动化、数据工厂、Mock、流水线 Worker | `supports_tool_calling=True` |
| `long_context` | 长文档需求分析、全量回归失败归因 | `context_window >= 64000` |
| `multimodal` | Playwright 截图视觉诊断、页面结构分析 | 多模态标记 |
| `embedding` | 知识库向量化 | `model_kind='embedding'` |
| `rerank` | 知识库混合检索重排 | `model_kind='rerank'` |
| `review` | 独立 Reviewer 复审模型 | `supports_structured_output=True` |

### 2.1 五级解析优先级
1. 任务级临时覆写（仅当用户具有权限且在团队白名单内）
2. 团队角色策略（`AgentTeam.role_model_policies_json[role]`）
3. Agent 角色模板默认模型（`AgentConfig.default_model_id`）
4. 组织内匹配目标能力标签的启用模型（按健康状态优先）
5. 组织默认 `chat` 模型（仅在能力满足当前角色要求时回退）

## 3. 连通性与能力三项探针（`POST /organizations/{org_id}/models/{model_id}/test`）

升级探针输出为结构化三项实测结论（禁止假绿）：
1. **连通性探针**：真实请求供应商 endpoint（经 `GuardedTransport` 防 SSRF；`test_double` 显式标记 `is_test_double=True`）。
2. **Tool Calling 探针**：发送单工具 Schema 验证模型真实返回 `ToolCallPart` 或显式报告不支持。
3. **Structured Output 探针**：请求固定 Pydantic JSON Schema 并校验反序列化成功。

## 4. 限流、超时、重试、降级与成本分离

- **错误分类器（`classify_model_error`）**：精确区分 `rate_limit (429)`、`timeout`、`connection_error`、`server_error (5xx)`、`auth_error (401/403)`、`bad_request (400)`、`capability_mismatch`。
- **重试与降级**：对 `rate_limit` / `timeout` / `connection_error` / `5xx`，先在当前模型执行受控退避重试（`<= max_retries`），失败后沿 `fallback_model_id` 链（最多 4 跳防环）切换备用模型，并将每次尝试的真实错误原因、重试决策与降级目标写入 `SuperAgentEvent` 与 `JobEvent`。
- **真实 vs 估算成本分离**：
  - `usage_source = "provider"`：来自厂商原生返回 `RunUsage(input_tokens, output_tokens)`，累加至 `total_input_tokens` / `total_output_tokens` / `total_cost_usd`；
  - `usage_source = "estimated"`：仅当厂商未回传 Usage 时按字符估算并单独计入 `estimated_tokens_used` / `estimated_cost_usd`，前端清晰标明“真实”与“估算”。
