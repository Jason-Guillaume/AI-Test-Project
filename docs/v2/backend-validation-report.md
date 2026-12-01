# AI-Test-Project V2 后端治理与测试验证报告

## 1. 后端代码治理成果

- **代码体量精简**：`backend/app` 从旧系统 792 文件 / 115,811 LOC 精简为 **92 文件 / 15,106 LOC**（**减少 87.0%**），彻底消除重复执行器、多重状态机、无效中间层与历史兼容死代码。
- **OpenAPI 零警告导出**：修复 `mocking/router.py` 通配运行时 Mock 路由导致 FastAPI OpenAPI 重复 `operation_id` 警告（设置 `include_in_schema=False`），导出 117 路径 / 158 操作完全干净。
- **依赖精简与容器兼容**：`backend/requirements.txt` 仅保留 27 个明确用途的直接依赖，零 `langgraph`；`backend/Dockerfile` 采用 `python:3.12-slim` 并支持可配置 `PIP_INDEX_URL` 与重试超时参数，已完成镜像构建与健康启动。

## 2. 实际执行的自动化测试命令与结果

执行命令：
```sh
cd backend
TEST_DATABASE_URL="postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test" \
SECRET_KEY="v2-local-dev-secret-key-at-least-32-chars" \
pytest tests/ -v
```

**实测结果：`14 passed in 18.83s`（0 failed，0 skipped）**

| 测试文件 | 测试用例 | 覆盖范围 | 结果 |
| --- | --- | --- | --- |
| `test_01_foundation_and_auth.py` | `test_health_ready_and_table_count` | `/healthz`、`/readyz`、表数量校验 | PASSED |
| `test_01_foundation_and_auth.py` | `test_no_langgraph_dependency_in_v2_requirements` | 依赖清单无 LangGraph | PASSED |
| `test_01_foundation_and_auth.py` | `test_auth_logout_revokes_token_and_change_password_invalidates_all` | 登出吊销 Token、改密全量失效 | PASSED |
| `test_01_foundation_and_auth.py` | `test_login_lockout_and_api_token_lifecycle` | 登录失败锁定、API Token 生命周期 | PASSED |
| `test_01_foundation_and_auth.py` | `test_ssrf_guard_blocks_private_and_metadata_ips` | SSRF 拦截内网与云元数据 IP | PASSED |
| `test_02_rbac_and_isolation.py` | `test_org_project_rbac_and_cross_tenant_isolation` | 组织/项目 RBAC 与跨租户越权拦截 | PASSED |
| `test_03_p2_p3_e2e_workflows.py` | `test_all_9_p2_p3_business_workflows` | 接口/测试管理/场景/缺陷与飞书分享回写/报告/数据工厂/Mock/自动化(Jenkins MCP SSE & Git HTTP)/安全测试 9 条端到端业务流 | PASSED |
| `test_04_p4_p5_agents_and_ai_eval.py` | `test_zero_langgraph_across_codebase_and_env` | 全库源码与 Python 环境零 LangGraph | PASSED |
| `test_04_p4_p5_agents_and_ai_eval.py` | `test_p4_agent_runtime_sse_approval_skill_mcp_and_casegen` | Pydantic AI、SSE 流式、审批门禁、Skill、MCP、AI 生成用例草稿→评审→提交闭环 | PASSED |
| `test_04_p4_p5_agents_and_ai_eval.py` | `test_p5_ai_evaluation_llm_agent_rag_asr_speaker_funasr_security` | LLM/Agent/RAG/ASR(JiWER)/说话人(RTTM DER)/FunASR 调优/AI 安全评测 | PASSED |
| `test_05_p6_p7_governance_and_security.py` | `test_database_governance_physical_vs_orm_exact_match` | 53 张物理表与 ORM 100% 匹配 | PASSED |
| `test_05_p6_p7_governance_and_security.py` | `test_transaction_rollback_and_concurrent_writes` | 事务回滚与 4 线程并发写入隔离 | PASSED |
| `test_05_p6_p7_governance_and_security.py` | `test_job_idempotency_and_non_idempotent_no_retry` | 任务幂等键去重与非幂等零重试 | PASSED |
| `test_05_p6_p7_governance_and_security.py` | `test_security_path_traversal_and_sqli_defense` | 路径穿越与 SQL 注入防护 | PASSED |
