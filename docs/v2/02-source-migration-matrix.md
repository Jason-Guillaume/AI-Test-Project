# 02 - 源码迁移与实现方式矩阵（P0-P1 冻结版）

> 本文件与根目录总控台账 [docs/source-migration-matrix.md](../source-migration-matrix.md) 及 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) 保持完全同步。

## 1. P1 已落地源码复用与实现明细

| 功能名称 | 实现方式 | 来源仓库 | 固定 Commit | 来源文件路径 | 许可证 | 直接复用 / 必要修改 | 对应测试 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 配置安全校验与容器启动规范 | `SOURCE_REUSE` | `fastapi/full-stack-fastapi-template` | `f8c6c147` | `backend/app/core/config.py`, `compose.yml` | MIT | 复用生产环境弱密钥阻断与 Compose 健康检查；剔除 SQLModel 与前端模板 | `test_01_foundation_and_auth.py` |
| 密码安全、JWT 签发与 API Token | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` | `backend/testjam/auth/{security,lockout}.py` | MIT | 复用 bcrypt/JWT/失败锁定逻辑；新增 `jti` 黑名单（`revoked_tokens`）与 `token_version` 全端失效 | `test_01_foundation_and_auth.py` |
| 凭据 Fernet 加密与脱敏 | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` | `backend/testjam/services/integration_crypto.py` | MIT | 落地于 `backend/app/core/crypto.py`，增加不可逆脱敏摘要 `mask_secret` | `test_02_rbac_and_isolation.py` |
| DNS Pinning SSRF 防护传输层 | `SOURCE_REUSE` | `jamofer/testjam` | `c23f6767` | `backend/testjam/services/outbound_http.py` | MIT | 直接复用 `GuardedTransport` / `AsyncGuardedTransport` 至 `backend/app/core/outbound_http.py` | `test_01_foundation_and_auth.py::test_ssrf_guard_blocks_private_and_metadata_ips` |
| 组织多租户、RBAC、统一异常与操作审计 | `CUSTOM_REQUIRED` | — | — | `backend/app/core/{deps,errors,logging,pagination}.py`, `modules/{system,projects}/` | — | 最小化自研 `Organization` 一级租户隔离、统一 `{code, message, request_id}` 信封与 `audit_logs` | `test_02_rbac_and_isolation.py` |
| 前端基础壳、表格、表单、详情与 OpenAPI 类型 | `SDK_INTEGRATION` | `ant-design/pro-components`, `openapi-typescript` | npm 稳定版 | `frontend/src/{layouts,components,pages,api}/` | MIT | 基于 `ProLayout`/`ProTable`/`ModalForm`/`ProDescriptions` 构建，不引入 Umi | `npm run typecheck && npm run build` + `p1-smoke.spec.ts` |

## 2. P2–P5 规划实现方式总览

- **P2（测试管理、接口定义、缺陷、报告）**：TestJam 后端 `SOURCE_REUSE`（测试套件/用例/计划/执行/JUnit 导入/缺陷/公开报告/Webhook）+ 最小化 `CUSTOM_REQUIRED`（OpenAPI/Excel/curl 接口定义导入与飞书缺陷分享回写）。
- **P3（API 自动化、UI 自动化、Mock、数据工厂、CI、安全测试）**：`schemathesis` (`SDK_INTEGRATION`) + `GeniusQA` 7 个工具模块 (`SOURCE_REUSE`) + `Faker` (`SDK_INTEGRATION`) + `Playwright Python` (`SDK_INTEGRATION`) + `WireMock` / `OWASP ZAP` / `Allure` / `Dagu-Jenkins-云效` (`SERVICE_INTEGRATION`)。
- **P4（Agent Runtime 与知识库）**：`pydantic-ai-slim` (`SDK_INTEGRATION`，零 LangGraph) + `MCP Python SDK` + `Playwright MCP` + `LiteLLM` / `Langfuse` + `pgvector`；交互参考 `ARTEX`（严禁复制 AGPL 源码）。
- **P5（AI 评测）**：`DeepEval`、`JiWER`、`pyannote.metrics` (`SDK_INTEGRATION`) + `Promptfoo` (`SERVICE_INTEGRATION`)，复用统一 `test_runs` / `test_results` 协议。
