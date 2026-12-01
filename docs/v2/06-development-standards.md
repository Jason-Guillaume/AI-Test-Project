# 06 - V2 开发与工程规范

## 1. 语言与代码规范
- 所有对话回复、文档、代码注释、错误提示文案与 UI 文案统一使用**中文**；标识符、路径、技术术语保留英文。
- 后端遵循模块化单体：每个模块只建 `models.py` / `schemas.py` / `service.py` / `router.py`，禁止无业务价值的单行转发封装层，禁止循环依赖。
- 事务边界：`service.py` 负责 `commit()`，确保业务写入与 `record_audit()` 原子提交；`router.py` 不直接写事务。
- 前端严格启用 TypeScript `strict`，所有 `src/` 导入使用 `@/` 别名，提示与弹窗统一使用 `App.useApp()`，接口实体类型由 `npm run gen:api` 自动生成。

## 2. 数据库与迁移规范
- 所有表结构变更必须通过 Alembic 迁移脚本管理，禁止手动修改库结构。
- 严禁触碰旧数据库 `testplatform_dev`；本地测试统一使用独立测试库 `testplatform_v2_test`。
- 每次新增表或字段必须同步更新 `docs/v2/04-database-design.md`，并核对全平台 40–60 张表预算。

## 3. 安全开发红线
- 严禁引入 `langgraph`（已写入 `test_01_foundation_and_auth.py` 自动化回归断言）。
- 凭据字段必须经 `core/crypto.py` Fernet 加密后落库，响应 Schema 与审计日志严禁出现明文。
- 所有出站 HTTP 请求必须走 `core/outbound_http.py` 的 `GuardedTransport`，禁止直接裸用无保护 `httpx.Client` 访问用户可控 URL。
- 禁止为尚未实现真实后端的模块创建空页面、静态假数据或不可用菜单。

## 4. 验收与提交门禁
- 后端：`pytest tests/ -v` 全绿 + Alembic 空库 `upgrade head` 成功；
- 前端：`npm run gen:api && npm run typecheck && npm run build` 全绿；
- 容器与浏览器：`docker compose -f docker-compose.v2.yml up -d --build` 健康 + Playwright E2E 通过；
- 禁止通过删测试、降断言、跳过业务逻辑制造虚假通过。
