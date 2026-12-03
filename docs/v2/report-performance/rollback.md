# Allure 报告静态卸载与缓存优化回退预案（Rollback Runbook）

> **核心原则**：任何时候回退都必须**保留全部历史与新增 Allure 报告目录、数据库记录与安全防护**，严禁执行破坏性删库或删卷操作；Nginx 与后端配置作为兼容对（compatible pair）同步切换。

---

## 1. 强制触发回退条件（任一命中立即止血）

1. **鉴权绕过或越权泄露**：过期/已吊销/跨项目/已删除报告仍返回 `200` 或 `304`，或外部可直接访问 `/_internal_allure/`。
2. **错误报告或资产缺失**：返回错误版本内容、MIME 类型错乱导致页面空白、历史版本链接或大附件加载失败。
3. **日志泄露**：应用日志、Uvicorn 日志或 Nginx 访问日志中出现明文公开分享令牌。
4. **流水线或通知回归**：定时调度、Codeup 检出、Allure 生成或飞书卡片推送异常。
5. **资源饱和或健康检查失败**：Nginx/FastAPI CPU 持续饱和、数据库连接池耗尽或 `/healthz` `/readyz` 探针失败。

---

## 2. 分级秒级回退开关（推荐优先使用，无需代码回滚）

### 级别 A：仅关闭 Redis 正向授权缓存（保留 Nginx 压缩与静态卸载）
适用场景：怀疑跨进程缓存失效延迟或 Redis 抖动。
```bash
# 在目标部署环境 .env / Compose 环境变量中设置：
V2_ALLURE_AUTH_CACHE_ENABLED=false
# 重启后端使开关生效（不影响已生成报告文件）：
docker compose -f docker-compose.v2.yml up -d --no-build backend
```
- **效果**：所有公开报告请求直连 PostgreSQL 单次关联查询（1 SQL/资产），仍保留 Nginx `X-Accel-Redirect`、Gzip 与 DB 连接即时归还保护。

### 级别 B：关闭 Nginx `X-Accel-Redirect` 静态卸载（回退至授权 FastAPI `FileResponse`）
适用场景：怀疑服务器只读挂载权限、外层反代重写或内部重定向路径异常。
```bash
V2_ALLURE_STATIC_OFFLOAD_ENABLED=false
V2_ALLURE_AUTH_CACHE_ENABLED=false
docker compose -f docker-compose.v2.yml up -d --no-build backend
```
- **本地实测验证结果**：本方案已在本地真实 Nginx + FastAPI + PG16 + Redis7 容器栈实测切换验证（关闭开关后 `verify_live_nginx_allure.py` 全部 13/13 项通过，返回 200 Gzipped `FileResponse`，DB 连接仍在鉴权后立即归还）。

### 级别 C：整对镜像与 Nginx 配置回退至基线 `6cf244f`
适用场景：需要完整回退至本次发布前状态。
1. 将 `frontend/nginx.conf` 与 `backend` / `rq-worker` / `scheduler` / `frontend` 镜像成对切回发布前备份版本；
2. **严禁删除** `atp_v2_storage` 与 `atp_v2_allure_reports` 两个持久化卷；
3. 注意：本次改造**零新增数据表、零新增 Alembic 迁移**，无需执行任何数据库降级脚本；若发布后已产出写入 `atp_v2_allure_reports` 的新版本报告，回退至旧代码前可先保留其下载归档 ZIP，待修复后再切回新版本即可继续在线预览。

---

## 3. 回退后核验清单

1. `curl -fsS https://<platform-domain>/healthz` 与 `/readyz` 返回 `200`。
2. 抽检 1 条历史 Allure 公开链接与 1 条已吊销链接，分别返回 `200` 与 `404`。
3. 抽检外部直访 `https://<report-domain>/_internal_allure/index.html` 返回 `404`。
4. 核查后端与 Nginx 日志无明文分享令牌、无持续 5xx 报错。
