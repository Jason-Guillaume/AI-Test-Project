# Knowledge Center V2 生产集成 — 授权 Staging 综合验收清单（IT28 / S01–S11）

> **候选测试实现 SHA**：`ef240049d904aa6b63d87a5b09492fee3c469cd6`  
> **覆盖范围**：整合 Runtime Reliability（`dbaf70d`）+ Knowledge Center V1（`5e7570c`）+ Knowledge Center V2 Hardening（`a3829f6`）+ 生产路径集成与预算安全收口（`ef24004`）全部历史与新增服务器验收门禁。  
> **当前状态**：**`NOT RUN`**（待维护者审阅并授权独立 Staging 环境、批准的测试预算及外部模型凭据后执行；禁止在未经授权时访问目标服务器或发起付费调用）。

## 1. Staging 最小验收矩阵（S01–S11）

| 门禁 | 真实环境验收项 | 覆盖增量 | 状态 | 验收证据 / 备注 |
|---|---|---|---|---|
| **S01** | 目标主机 CPU/RAM/磁盘/DB 连接池/Redis 持久化实测选型、固定候选 SHA 镜像、密钥隔离、内网 PG/Redis（零公网暴露）、`/healthz` & `/readyz` | Runtime + V2 | `NOT RUN` | 待授权 Staging 主机执行 |
| **S02** | 生产脱敏样本全量备份并恢复至独立临时库；核对 Alembic 单一 head、103 张表一致性、历史 RAG 检索兼容；`--dry-run` 演练旧引用修复脚本 | V1 + V2 + IC08 | `NOT RUN` | 待授权 Staging DB 执行 |
| **S03** | 独立 `atp_agent` / `atp_pipeline` / `atp_background` RQ Worker 洁净注册；前端等价 `async_index=true` 上传 → 真实 Redis/RQ 索引提交 → 恰好 1 个持久化自动摘要任务 | Runtime + IC04 | `NOT RUN` | 本地单进程已验 IT11–IT13；跨进程待 Staging 验证 |
| **S04** | 使用批准的真实 Chat Provider 跑非敏感 PRD/API/缺陷/长文档样本；人工复核原文证据锚点准确性、真实 Token/费用账单与质量 | IC01 + IC05 | `NOT RUN` | 需提前批准外部模型费用上限 |
| **S05** | 真实跨进程 `SIGKILL` 硬杀正在执行多分片摘要的 RQ Worker（在首个检查点落盘后），新 Worker 接管恢复；验证检查点复用、预算不重置、无重复当前发布、模糊计费保守保留 | Runtime + IC01 + IC06 | `NOT RUN` | 本地已验单进程恢复与 PG Barrier 竞态（IT17–IT19）；跨进程硬杀为服务器阻塞门禁 |
| **S06** | Redis 瞬时故障注入、队列 UNKNOWN 安全保护、任务取消/恢复/围栏与并发发布压测；验证无误杀活跃任务 | Runtime + IC06 | `NOT RUN` | 待 Staging 故障注入演练 |
| **S07** | 代表性多文档库全量续跑（cap=20），验证真实分母覆盖、零重复文档调用、`auto_summarize` 关闭时零被动调用 | IC02 + IC03 | `NOT RUN` | 本地已验 45 篇 & 305 篇（IT05/IT08–IT10） |
| **S08** | 真实 SuperAgent Supervisor/Worker 委派、开启 `use_summary_routing` 后核对活动流 `summary_routing_trace` 与原始分片引证、SSE 断线重连回放、Tool/Skill/MCP 授权审计边界 | Runtime + IC07 | `NOT RUN` | 本地已验确定性适配路径（IT21–IT23） |
| **S09** | 2,000+ 测试用例流水线 + Allure 报告 + 脱敏实时日志 + 并发 SuperAgent / 索引 / 有界摘要回填混合负载；实测队列滞后、首事件耗时、内存、CPU、DB 连接与错误率 | Runtime + 性能 | `NOT RUN` | 先采集基线再加压，按实测主机容量评估 |
| **S10** | TLS / 反向代理下 SSE 流式传输与认证；Chromium / Firefox / WebKit 跨浏览器矩阵、桌面/移动端响应式与既有业务全回归 | V1 + V2 + IT24–IT25 | `NOT RUN` | 本地已完成 Chromium 验收；Firefox/WebKit 待 Staging 补齐 |
| **S11** | 备份恢复与回滚演练：关闭 `auto_summarize` / `use_summary_routing` 验证原始 RAG 与阅读器零中断；严禁破坏性 Schema 降级 | 迁移回滚 | `NOT RUN` | 待 Staging 演练 |

## 2. 执行前置审批清单
1. 维护者确认目标 Staging 主机与独立临时数据库地址；
2. 明确批准真实 Chat Provider 账号、模型名称与测试费用硬上限；
3. 确认仅使用非敏感脱敏测试文档，不触碰生产库与受保护分支 `main`。
