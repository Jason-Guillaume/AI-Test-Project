# 05 - V2 统一 API 契约规范

## 1. 全局协议约定

- **路由前缀**：所有业务接口统一挂载于 `/api/v1/*`；仅 `/healthz`（存活）与 `/readyz`（数据库就绪）位于根路径。
- **OpenAPI 事实源**：后端自动暴露 `/api/v1/openapi.json`，前端通过 `backend/scripts/export_openapi.py` + `npm run gen:api`（`openapi-typescript`）生成 `frontend/src/api/schema.d.ts`。
- **请求追踪**：全链路中间件注入/透传 `X-Request-ID`，写入结构化日志与错误响应体。
- **统一分页**：请求参数 `page`（≥1，默认 1）、`page_size`（1–100，默认 20）；响应结构 `{"items": [...], "total": 0, "page": 1, "page_size": 20}`。
- **统一错误信封**：`{"code": "ERROR_CODE", "message": "中文错误描述", "request_id": "..."}`。
  - `401`：未提供令牌 / 令牌过期（`TOKEN_EXPIRED`）/ 已吊销（`TOKEN_REVOKED`）
  - `403`：已认证但角色权限不足（`FORBIDDEN`）
  - `404`：资源不存在或跨组织/跨项目无权访问（防越权探测）
  - `409`：唯一约束冲突（用户名/邮箱/Slug/Key 重复）
  - `422`：Pydantic 参数校验失败（`VALIDATION_ERROR`）
  - `423`：连续错密账号锁定（`ACCOUNT_LOCKED`）

## 2. P1 已上线端点清单（34 个业务端点 + 2 个探针）

| 模块 | 方法与路径 | 说明 | 权限要求 |
| --- | --- | --- | --- |
| Health | `GET /healthz` · `GET /readyz` | 存活与数据库就绪探针 | 公开 |
| Auth | `POST /api/v1/auth/register` · `POST /api/v1/auth/login` | 注册与登录（含失败锁定） | 公开 |
| Auth | `POST /api/v1/auth/logout` · `GET /api/v1/auth/me` · `POST /api/v1/auth/change-password` | 退出吊销、当前用户、改密全端失效 | 已登录 |
| Users | `GET/POST /api/v1/users` · `PATCH /api/v1/users/{user_id}` · `POST /api/v1/users/{user_id}/reset-password` | 平台用户管理 | 平台管理员 |
| Organizations | `GET/POST /api/v1/organizations` · `GET/PATCH/DELETE /api/v1/organizations/{organization_id}` | 组织 CRUD（软删除） | 登录 / 组织 `admin` / `owner` |
| Org Members | `GET/POST /api/v1/organizations/{organization_id}/members` · `PATCH/DELETE .../members/{user_id}` | 组织成员与角色管理 | 组织 `member` / `admin` |
| API Tokens | `GET/POST /api/v1/api-tokens` · `DELETE /api/v1/api-tokens/{token_id}` | 个人 API 令牌创建与吊销 | 本人 |
| Audit & Dashboard | `GET /api/v1/audit-logs` · `GET /api/v1/dashboard/overview` | 审计分页检索与工作台概览 | 已登录（按组织隔离） |
| Projects | `GET/POST /api/v1/projects` · `GET/PATCH/DELETE /api/v1/projects/{project_id}` · `POST .../archive` · `POST .../restore` | 项目 CRUD 与归档恢复 | 组织 `admin` / 项目 `viewer`/`owner` |
| Project Members | `GET/POST /api/v1/projects/{project_id}/members` · `PATCH/DELETE .../members/{user_id}` | 项目成员 RBAC（须先属同一组织） | 项目 `viewer` / `owner` |
| Environments | `GET/POST /api/v1/projects/{project_id}/environments` · `PATCH/DELETE .../environments/{env_id}` | 环境管理（禁止直接删默认环境） | 项目 `viewer` / `tester` / `owner` |
| Credentials | `GET/POST /api/v1/projects/{project_id}/credentials` · `PATCH/DELETE .../credentials/{credential_id}` | Fernet 加密凭据（仅返脱敏摘要） | 项目 `viewer` / `owner` |
| Targets | `GET/POST /api/v1/projects/{project_id}/targets` · `DELETE .../targets/{target_id}` | 授权出站目标白名单 | 项目 `viewer` / `owner` |
