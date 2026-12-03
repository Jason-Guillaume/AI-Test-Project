# 开源技术参考与复用台账（Allure 交付优化与 Agent 加固）

> **合规原则**：严格保留当前已锁定的技术栈与依赖版本，未引入任何新的外部付费服务、OSS/CDN、新 Agent 框架或 AGPL/GPL/无证源码；所有优化均基于既有官方模块与原生能力实现，不新增数据库表（维持 91 表基线）。

| 参考项目 / 规范 | 锁定版本 / 许可证 | 本次应用方式与源码落点 | 边界与未采用项说明 |
| --- | --- | --- | --- |
| **Nginx** (`nginx:alpine`) | `1.31.9`（2-Clause BSD） | 复用官方 `ngx_http_gzip_module`、`ngx_http_gzip_static_module`、`ngx_http_proxy_module`（`X-Accel-Redirect` + `upstream keepalive`）、`ngx_http_map_module`（日志脱敏）与 `sendfile`/`tcp_nopush`；落点：[frontend/nginx.conf](../../../frontend/nginx.conf) | 仅使用官方镜像自带模块，未编译第三方模块；不开启共享 `proxy_cache` 避免令牌 URL 跨用户缓存泄露 |
| **Allure 2 CLI** (`allure-framework/allure2`) | `2.32.2`（Apache-2.0） | 严格维持现有固定版本 `2.32.2` 与多文件不可变目录结构，保留历史趋势与附件协议；落点：[backend/Dockerfile](../../../backend/Dockerfile)、[allure_publisher.py](../../../backend/app/modules/automation/allure_publisher.py) | 未迁移至 Allure 3；未用单文件 HTML 替代历史多文件报告（避免大报告首屏解析与附件内联膨胀） |
| **FastAPI / Starlette** | 锁定于 `backend/requirements.txt`（MIT / BSD-3） | 复用 `Response` / `FileResponse`、条件请求处理与依赖注入；鉴权完成后立即调用 `db.close()` 归还连接池；落点：[reports/router.py](../../../backend/app/modules/reports/router.py)、[allure_delivery.py](../../../backend/app/modules/reports/allure_delivery.py) | 保留 `FileResponse` 作为可配置回退与历史目录兼容路径 |
| **PostgreSQL 16 + SQLAlchemy 2.x** | `pgvector/pgvector:0.8.0-pg16`（PostgreSQL License / MIT） | 复用既有 B-Tree 主键与唯一索引合并三表关联查询，以及 `SELECT ... FOR UPDATE` 实现轮次 CAS 围栏；落点：[allure_delivery.py](../../../backend/app/modules/reports/allure_delivery.py)、[conversation_turns.py](../../../backend/app/modules/agents/conversation_turns.py) | 零新增数据表、零强制结构迁移 |
| **Redis 7.4** (`redis:7.4-alpine` + `redis-py`) | `7.4`（RSALv2/SSPLv1 镜像仅作为标准内存服务，客户端 MIT） | 复用既有 Redis 实例提供可选短 TTL 正向授权哈希缓存与 `SADD`/`SMEMBERS` 失效索引，异常自动回退 DB；落点：[allure_auth_cache.py](../../../backend/app/modules/reports/allure_auth_cache.py) | 不缓存文件内容或明文令牌，不作为唯一授权数据源 |
| **Pydantic AI** (`pydantic-ai-slim`) | `2.77.0`（MIT） | 维持唯一 Agent 运行时与 `WrapperModel` / `DeferredToolResults` 协议；落点：`backend/app/modules/agents/` | 严格禁止引入 `langgraph*` |
| **Playwright** | `1.64.0`（Apache-2.0） | 复用既有前端 Playwright 环境执行 300/2,000 用例冷热 20 采样、失败用例与附件计时、10/20 并发观众压测及 5 条 SuperAgent 浏览器旅程验收 | 仅用于测试与基准证据采集 |
