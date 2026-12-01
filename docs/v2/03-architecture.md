# 03 - AI-Test-Project V2 系统架构文档

## 1. 架构风格与核心原则

采用**模块化单体架构（Modular Monolith）**，彻底消除旧系统 12 个顶层平铺目录职责重叠、多套状态机并存及单行转发抽象层的问题。

全平台只允许存在**一套**：用户及权限体系、项目及环境体系、API 契约与错误信封、数据库连接与事务、测试资产体系、任务执行体系、测试结果协议、报告体系、Agent Runtime（Pydantic AI，禁用 LangGraph）、模型配置体系、凭据管理体系与归档生命周期规范。

## 2. 后端模块化目录结构

```text
backend/
  alembic/versions/0001_v2_baseline.py   # 全新基线迁移（P1 11 张核心表）
  scripts/
    seed_admin.py                        # 幂等管理员初始化（禁止弱密码/明文输出）
    export_openapi.py                    # 导出 OpenAPI Schema 供前端生成强类型
  app/
    main.py                              # 唯一 FastAPI 工厂、中间件、健康探针与路由挂载
    core/                                # 唯一公共内核
      config.py / database.py / errors.py / logging.py / pagination.py
      security.py / crypto.py / outbound_http.py / deps.py
    modules/
      system/                            # P1 已交付：用户、认证吊销、组织、成员、API Token、操作审计、概览
      projects/                          # P1 已交付：项目、成员 RBAC、环境、加密凭据、授权出站目标
      [P2-P5 规划模块: test_management, api_testing, defects, reports, data_factory, mocking, web_testing, security_testing, automation, agents, knowledge, ai_evaluation]
```

**模块协作红线**：
- 每个模块保持 `models.py` / `schemas.py` / `service.py` / `router.py` 扁平四件套；
- 禁止循环依赖；跨模块调用只通过目标模块 `service.py` 公开方法；
- 禁止无实际业务价值的单行转发 Manager/Facade/Handler。

## 3. 前端模块化架构

```text
frontend/src/
  api/
    schema.d.ts          # openapi-typescript 从后端 OpenAPI 自动生成
    client.ts            # 唯一 Axios 实例（Bearer 注入、错误信封解包、401 登出回调）
    endpoints.ts         # 强类型业务 API 方法
  auth/AuthContext.tsx   # 全局认证态、服务端登出吊销、RequireAuth / RequireAdmin 守卫
  components/            # 统一基础组件：PageShell、StatusView（加载/空态/错误重试）
  layouts/AppLayout.tsx  # 基于 Ant Design ProComponents ProLayout 的统一菜单与顶栏
  pages/                 # 仅包含已具备真实后端与持久化的页面（零空页面、零虚假菜单）
    Login / Dashboard / Organizations / Projects / AuditLogs / AdminUsers
```

## 4. 纵深安全架构

1. **认证与会话吊销**：JWT 强制携带 `sub`、`jti`、`ver`、`exp`；退出登录写入 `revoked_tokens` 立即吊销；改密/停用账号递增 `users.token_version` 实现全端即时失效；连续 5 次错密自动锁定 15 分钟。
2. **多租户 RBAC 隔离**：`Platform Admin > Organization (owner/admin/member) > Project (owner/tester/viewer)`；跨组织与跨项目未授权探测统一返回 `404` 隐藏资源存在性，角色不足返回 `403`。
3. **凭据加密**：`credentials.encrypted_value` 使用 `Fernet` 加密落库，API 仅返回 `masked_value`，响应体与审计日志严禁出现明文。
4. **SSRF 防护**：后端所有出站请求统一走 `core/outbound_http.py`（DNS 一次性解析 + 非公网/元数据 IP 阻断 + IP Pinning + 禁重定向），外部测试必须校验 `authorized_targets`。
