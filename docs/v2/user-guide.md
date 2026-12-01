# AI-Test-Project V2 使用手册

## 1. 登录与基础组织/项目配置

1. 打开前端页面（默认 `http://127.0.0.1:5180`），使用初始化的管理员账号或受邀成员账号登录。
2. **组织管理**（`/organizations`）：创建组织、维护成员与组织角色。
3. **项目管理**（`/projects`）：在组织下创建项目，并配置**测试环境**（Base URL、变量）与**加密凭据**（API Key/Token/账号，落库加密、响应脱敏）。

## 2. 核心测试业务闭环

- **接口测试**（`/api-testing`）：支持手工新建或通过 OpenAPI / Excel / curl 批量导入接口定义，管理接口用例并执行单接口或 Schemathesis 契约校验。
- **测试管理**（`/test-management`）：统一管理手工/API/UI/脚本测试用例（含版本快照与评审）、测试套件、测试计划及多步骤业务场景，支持批量编辑、归档与恢复。
- **缺陷管理**（`/defects`）：从失败执行一键提单或独立登记缺陷；支持生成**匿名分享链接**（`/share/defects/:token`，适配飞书分享）以及外部评审与解决状态回写。
- **测试报告**（`/reports`）：按项目与时间维度查看统一测试结果聚合、通过率统计并导出 JSON/HTML 报告。

## 3. 自动化与效率工具箱

- **自动化与 CI**（`/automation`）：管理 Web UI（Playwright Python）自动化用例、Jenkins/Dagu/云效流水线（含 Jenkins MCP SSE/数组返回兼容）、以及纯 HTTP Git 仓库与分支信息。
- **测试工具箱**（`/toolbox`）：
  - **数据工厂**：内置 7 组无副作用数据工具（编码、哈希、Crontab、JSON/YAML、随机/Faker 批量生成）。
  - **动态 Mock**：按项目配置路径与响应模板，运行时按规则匹配返回。
  - **安全测试**：在项目授权域名白名单内执行安全基线检查或对接 OWASP ZAP 扫描。

## 4. AI Agent 工作台、模型/知识库与 AI 评测

- **AI 中心**（`/ai-center`）：
  - **LLM 模型中心**：登记 OpenAI-Compatible / Anthropic-Compatible / 国内模型供应商，配置模型能力标签（流式、Tool Calling、结构化输出）并测试连通性。
  - **知识库（RAG）**：按项目上传/切分业务文档并进行混合检索。
  - **MCP 管理**：接入外部 MCP 服务并发现可用工具。
- **Agent 工作台**（`/agent-workbench`）：选择预设 Agent（接口助手、用例生成专家、缺陷分析专家等）发起 SSE 流式对话；高风险操作会暂停并弹出人工审批确认；生成的测试用例草稿需经人工评审后再正式入库。
- **AI 评测中心**（`/ai-evaluation`）：创建数据集并执行 LLM、Agent、RAG、ASR（CER/WER）、FunASR 参数调优、说话人（RTTM DER）及 AI 安全评测。

## 5. 系统审计与用户管理

- **操作审计**（`/audit-logs`）：追溯组织、项目、认证、审批及关键配置变更记录。
- **用户管理**（`/admin/users`，仅平台管理员）：管理平台账号启用/禁用与角色。
