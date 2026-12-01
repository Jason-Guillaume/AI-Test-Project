# AI-Test-Project V2 安全治理与验证报告

## 1. 安全架构与基线控制

| 安全域 | 实现机制 | 验证测试 | 状态 |
| --- | --- | --- | --- |
| 认证与会话安全 | `bcrypt` 强哈希密码、JWT 短期令牌、登出立即写入 `revoked_tokens` 吊销表、修改密码全量作废历史会话、连续失败登录锁定 | `test_01_foundation_and_auth.py` | **已通过** |
| 凭据加密与防泄露 | 对称加密（Fernet / `cryptography`）落库存储，API 响应/审计日志/Agent 上下文一律脱敏不回显明文密钥；禁用硬编码默认生产管理员密码 | `test_01_foundation_and_auth.py`, `test_02_rbac_and_isolation.py` | **已通过** |
| 多租户与 RBAC 越权防护 | 所有业务接口在后端强制校验组织成员与项目角色，跨组织/跨项目读取与写入一律返回 `403/404` | `test_02_rbac_and_isolation.py` | **已通过** |
| SSRF 防护 | DNS 解析预检 + 拦截私网/回环/链路本地/云元数据 IP（如 `169.254.169.254`）+ IP Pinning 传输层防 DNS Rebinding | `test_ssrf_guard_blocks_private_and_metadata_ips` | **已通过** |
| 路径穿越与 SQL 注入防护 | 制品/文件访问强制路径归一化并校验根目录逃逸；全库使用 SQLAlchemy 2.x 参数化查询，拒绝恶意 SQL 载荷 | `test_security_path_traversal_and_sqli_defense` | **已通过** |
| XXE 防护 | 复用 GeniusQA XML 工具已全部替换为 `defusedxml` 禁止外部实体解析 | `test_03_p2_p3_e2e_workflows.py` | **已通过** |
| Agent 与 MCP 安全边界 | 高风险工具必须经 `args_hash` 绑定的人工审批；Agent 严禁绕过业务服务直连数据库；知识库/MCP/外部网页返回内容一律标记为 `UNTRUSTED_KNOWLEDGE` / 不可信数据；不开放默认不受限 Shell/文件系统工具 | `test_04_p4_p5_agents_and_ai_eval.py` | **已通过** |
| 安全测试授权红线 | 主动安全扫描前强制校验目标域名是否在项目已授权白名单内，防止未经授权扫描外部/生产目标 | `test_03_p2_p3_e2e_workflows.py` | **已通过** |

## 2. 生产部署安全注意事项

1. 部署前必须在环境变量中设置高强度随机 `SECRET_KEY`（>= 32 字符）与独立 `CREDENTIAL_ENCRYPTION_KEY`，严禁沿用开发示例密钥。
2. 首次初始化管理员请使用 `python scripts/seed_admin.py` 并设置强密码，严禁在生产环境使用弱口令。
3. 建议在前端 Nginx 或上游网关层启用 HTTPS（TLS 1.2+）、HSTS 与合理的请求速率限制。
