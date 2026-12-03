# Allure 报告高性能安全交付与 SuperAgent 稳定性加固设计说明（P1–P4）

![Allure 静态报告受控交付架构对比](assets/report-delivery-architecture.png)

---

## 1. 报告交付架构改造（P1–P3）

### 1.1 P1：压缩、连接复用与 `.gz` 原子伴生预压缩
- **Nginx 服务端压缩（[frontend/nginx.conf](../../../frontend/nginx.conf)）**：启用 `gzip on`、`gzip_comp_level 4`、`gzip_min_length 1024`、`gzip_vary on`、`gzip_proxied any`，仅压缩可压缩文本类型（HTML/JS/CSS/JSON/XML/SVG/Plain），明确跳过 PNG/JPEG/ZIP 等已压缩格式。
- **上游 Keep-Alive 复用**：定义 `upstream atp_backend { server backend:8001; keepalive 32; keepalive_requests 1000; keepalive_timeout 60s; }` 并配合 `proxy_http_version 1.1` 与 `proxy_set_header Connection ""`，同时原样保留 `generate-cases`（600s）与 `agent-sessions/.../stream`（`proxy_buffering off` + 600s）策略。
- **原子 `.gz` 伴生文件（[allure_delivery.py](../../../backend/app/modules/reports/allure_delivery.py)）**：由 `ALLURE_PRECOMPRESS_GZIP_SIDECARS=true` 控制，在不可变报告原子重命名发布前（且在打包原始可下载 ZIP 之后）对 `>= 1024 B` 的文本资产以 level 5 原子生成 `.gz` 并对齐 `mtime`，配合 Nginx `gzip_static on` 消除重复实时压缩 CPU 开销。
- **边缘 HTTPS / HTTP/2 语法兼容**：针对生产边缘 Nginx >= 1.25.1（如当前容器 `nginx/1.31.9`）提供 `listen 443 ssl; http2 on;` 参考配置，并注明旧版本 `listen 443 ssl http2;` 兼容写法（详见 [deployment-runbook.md](../ci-delivery/deployment-runbook.md)）。

### 1.2 P2：独立只读报告卷与授权 `X-Accel-Redirect` 卸载
- **独立报告根目录隔离（[storage.py](../../../backend/app/core/storage.py)）**：
  - 新增 `ALLURE_REPORT_ROOT`（Compose 映射到专用卷 `atp_v2_allure_reports:/data/allure-reports`），**绝不向 Nginx 暴露承载日志/截图/归档的通用 `atp_v2_storage` 卷**。
  - `frontend`（Nginx）容器仅以 `:ro` 只读方式挂载 `atp_v2_allure_reports:/srv/allure-readonly:ro`，并配置 `location ^~ /_internal_allure/ { internal; alias /srv/allure-readonly/; sendfile on; tcp_nopush on; etag on; gzip_static on; ... }`。
  - 历史旧版本路径（位于通用存储卷 `project_*/allure*`）经 `resolve_allure_bundle_dir()` 自动识别为非独立报告卷，优雅走授权 `FileResponse` 回退，保障 100% 历史链接兼容且不扩大 Nginx 暴露面。
- **零信任路径校验与安全头传递**：
  - 严格拒绝 `\x00`、反斜杠、控制字符、`..`、编码穿越（`%00`/`%2e`/`%2f`/`%5c`）、绝对路径与逐级符号链接逃逸（`403 SYMLINK_ESCAPE_BLOCKED`）。
  - `X-Accel-Redirect` 内部 URI 严格从 `target.relative_to(get_allure_reports_root())` 经 URL 编码生成，绝不拼接原始请求路径，也绝不信任客户端传入的内部重定向头。
  - 同时在 FastAPI 与 Nginx 内部 `location` 显式下发 `X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer` 与 `Content-Security-Policy`。
- **彻底消除 DB 连接池与线程池互锁**：
  - `reports/router.py` 在完成鉴权与资源描述符解析后**立即调用 `db.close()` 归还数据库连接**，再返回 `X-Accel-Redirect` 或 `FileResponse`，确保无论卸载还是回退模式均绝不跨文件流式传输占用 DB 连接。
- **一键回退开关**：通过 `ALLURE_STATIC_OFFLOAD_ENABLED=false` 与 `ALLURE_AUTH_CACHE_ENABLED=false` 可在不改代码、不删报告数据的前提下即时回退至纯授权 `FileResponse` 与直连 DB 校验。

### 1.3 P3：单次关联鉴权、可失效 Redis 缓存、安全缓存与日志卫生
- **单次关联查询与 PostgreSQL `EXPLAIN ANALYZE`**：
  - [allure_delivery.py](../../../backend/app/modules/reports/allure_delivery.py) 将 `AllureReportVersion`、`Report`、`PublicReport` 三表合并为单条关联 SQL，同时校验 `version_id`、`is_cleaned=false`、`project_id` 归属、`deleted_at IS NULL`、`share_token`、`revoked_at IS NULL` 与 `expires_at > now`。
  - PostgreSQL 16 `EXPLAIN (ANALYZE, BUFFERS)` 实测全部命中既有 B-Tree 主键与唯一索引（`allure_report_versions_pkey`、`ix_reports_deleted_at`/`reports_pkey`、`ix_public_reports_share_token`），执行时间 `0.040 ms`，**无需新增任何数据库表或冗余迁移（严格维持 91 表基线）**。
- **跨进程即时失效的 Redis 正向缓存（[allure_auth_cache.py](../../../backend/app/modules/reports/allure_auth_cache.py)）**：
  - 缓存键使用 `atp:allure:pubauth:<sha256(share_token)>:<version_id>`，仅保存目录与过期元数据，严禁缓存明文令牌或文件内容；TTL 取 `min(ALLURE_AUTH_CACHE_TTL_SECONDS, 60, remaining_expiry_seconds)`。
  - 同步维护 `share` / `report` / `version` 索引集合，在分享撤销、报告软删除/恢复/永久清除、版本清理时立即删除关联键；Redis 异常或不可达时静默回退 PostgreSQL，绝不绕过鉴权。
- **分层安全缓存与鉴权前置 304**：
  - 敏感测试数据与入口页面（`index.html`、`widgets/*`、`data/*`、`history/*`、`export/*`）：强制 `Cache-Control: private, no-store`（不下发 ETag，禁止浏览器磁盘留存业务测试结果）。
  - 通用非敏感 Allure 2 UI 壳资源（`app.js`、`styles.css`、`favicon.ico`、`plugin/*`、字体）：下发 `Cache-Control: private, no-cache, must-revalidate` 与与 Nginx 原生格式对齐的秒级 `ETag`（兼容 `.gz` 伴生文件 ETag）。所有条件请求（`If-None-Match` / `If-Modified-Since`）均在完整鉴权后判定 304，吊销或过期后携带旧 ETag 立即返 `404`。
- **全链路日志令牌脱敏**：
  - 应用层 [redaction.py](../../../backend/app/core/redaction.py) + [logging.py](../../../backend/app/core/logging.py) + [main.py](../../../backend/app/main.py) 同时脱敏 FastAPI 中间件与 `uvicorn.access` 日志中的公开分享令牌；
  - Nginx 层通过 `map $request_uri $atp_redacted_uri` 与 `map $http_referer $atp_redacted_referer` 脱敏请求路径与 Referer 中的分享令牌。

---

## 2. SuperAgent 稳定性定向加固（P4）

基于实证复现结果（详见 [findings.md](../superagent/release-hardening/findings.md)），未改动 91 表基线与既有 V0–V5 架构，仅对确认风险实施最小闭环修复：

1. **P4-A 会话轮次租约围栏（[conversation_turns.py](../../../backend/app/modules/agents/conversation_turns.py)、[conversation_recovery.py](../../../backend/app/modules/agents/conversation_recovery.py)、[conversation_router.py](../../../backend/app/modules/agents/conversation_router.py)）**：
   - 在 `SuperAgentIdempotencyRecord.response_json` 引入单调递增 `attempt_epoch` 与唯一 `attempt_token`，所有认领/接管/检查点/完结/失败均经 PostgreSQL `SELECT ... FOR UPDATE` 执行 CAS 校验。
   - 新增 `renew_conversation_turn_lease()`，流式生成期间按心跳续期，检测到租约被新尝试接管时立即终止过期计算并返回 `CONVERSATION_TURN_STALE`。
   - 助手消息落库前经 `assert_and_checkpoint_turn()` 行锁复核归属，过期写入自动回滚，杜绝重复助手消息与覆盖已提交完成态。
2. **P4-B 会话隔离任务幂等键与崩溃检查点恢复**：
   - 新增 `build_turn_task_idempotency_key(session_id, client_message_id)`（`turn:s{session_id}:{sha256[:40]}`），彻底消除跨会话碰撞与 80 字符截断碰撞。
   - 将 `assistant_message_id`、`checkpoint_kind`（`answer`/`clarify`/`handoff`/`task_create`）与 `AgentMessage` 同事务原子提交；重试时经 `recover_committed_turn_outcome()` 优先复用已提交任务与助手消息，并在待交接恢复时重新校验权限、上下文与团队策略。
3. **P4-C 外部工具与预算对账验证**：
   - 核实 V2 审批回执/不确定态与 V3 逐请求预算租约机制有效，并补充延迟核销（租约过期回收为 `uncertain` 后迟到核销返回 `False`）、租约续期、未知单价 fail-closed 与 `actual_billed_cost_usd` 严格隔离测试。
