# 基线盘点与缺陷核验记录（Baseline & Findings）

[返回当前工程入口](../current.md) · [实施与契约说明](implementation-and-contracts.md) · [发布判定](release-decision.md)

## 1. 仓库基线与环境信息

| 项 | 基线记录 |
| --- | --- |
| 评审参考基线 | `36541bb47d82ba7124f32b4ee42b9b7831bb4ea1`（2026-12-10，`origin/main` 与 `origin/develop`） |
| 集成前最新分支基线 | `c925221`（`develop` / `codex/runtime-reliability` 起点，含全栈核心状态机与前端分包修复） |
| 工作分支 | `codex/runtime-reliability`（不直推 `main`，保留全部历史迁移与业务能力） |
| Wave 1/2 集成提交 | `ef03f39ae7a03948a620a951d365f7fe92e2fd95`（运行可靠性、会话连续性、流水线脱敏日志与部署加固） |
| Wave 3 纯重构提交 | `921535243cfb00ce1021246cee2ec3cfebe14783`（`agents/` 纯叶模块归组至 `context/` 与 `artifacts/`） |
| 隔离测试环境 | PostgreSQL 16 (`atp-runtime-pg`, `127.0.0.1:56439`, `testplatform_v2_test`) + Redis 7 (`atp-runtime-redis`, `127.0.0.1:56440`) |
| 运行时工具链 | Python 3.14.5 (`backend/.venv`)、Node v24.22.3、Docker Engine、Playwright/Chromium |
| Alembic 单一头部 | `pipeline_attempt_history`（24 字符 <= 32 字符限制，单 head，无破坏性删表） |

## 2. R01–R14 原始发现核验与增量复查

以下逐条对照 `AI-Test-Project-V2-Optimization-Implementation-Plan.md` 第 2 节登记表，结合代码库实况与 Wave 0 专项审计记录发现的问题及二次发现的深层边界缺陷：

| ID | 优先级 | 核验结论（相对 `36541bb` 基线） | Wave 0 二次审计补充发现 | 最终处置 |
| --- | --- | --- | --- | --- |
| R01 | P0 | **已复现**。分片刷盘与超长行存在绕过重叠脱敏风险。 | `secrets=[]` 时 `_safe_progress` 放行普通字母前缀；进程退出尾字节排空上限 64KiB 存在截断风险。 | 已修复并验证 |
| R02 | P0 | **已复现**。默认 Compose 暴露端口且允许开发默认值，生产加密配置未显式透传。 | `frontend/nginx.conf` 遗漏流水线日志 SSE 路由防缓冲配置；`config.py` 需拦截开发派生 Fernet 密钥与重复轮换密钥；缺少 env 模板与运维脚本。 | 已修复并验证（服务器实网待验收） |
| R03 | P0 | **已复现**。单消费者共享 `atp_execution` 队列，长流水线阻塞 Agent 节点。 | 普通 `Job` 未用 `phase` 区分 `dispatched` 与 `running`；`dispatch_pending_jobs` 单条 503 会中断同批入队。 | 已修复并验证 |
| R04 | P1 | **已复现**。终态重连可提前结束，跨进程轮询受单页上限限制。 | 高频瞬态 delta 叠加 `channel.needs_replay` 溢出存在活锁；`stream.reconnect` 正常轮转误耗前端重试次数；发送流返回前未 `db.close()`。 | 已修复并验证 |
| R05 | P1 | **已复现**。历史 lookahead 被 500 截断，前 100 轮升序投影丢失最新轮次。 | 前端 `getNextPageParam` 在单侧游标耗尽时伪造 `1`；单轮历史接口未透传 `before_id`。 | 已修复并验证 |
| R06 | P1 | **已复现**。重试复用固定路径并截断覆写历史日志。 | 中断收口 `_record_interruption` 未回填 `duration_ms`/`size_bytes`/`sha256`；合并总日志全量读入内存存在 OOM 风险。 | 已修复并验证 |
| R07 | P1 | **已复现**。日志抽屉轮询无界拼接，UTF-8 跨页解码与 SSE 生命周期脆弱。 | `JobLogDrawer` 未处理 `event: reconnect` 与 `event: reset` 竞态、`AuthExpiredError` 未停重试、大日志未从尾部窗口加载。 | 已修复并验证 |
| R08 | P1 | **已复现**。收口可将成功流水线与失败/误报 TestRun 混写。 | `get_pipeline_run` 遇 `cancelled` 直接改状态留僵尸步骤；`succeeded` 缺证据时 `PipelineRun` 与 `TestRun` 状态矛盾；归档前未先 `check_claim`。 | 已修复并验证 |
| R09 | P1 | **已复现**。RQ 查找混淆缺失与 Redis 传输异常。 | `probe_claim` 比较 naive/aware UTC 抛 `TypeError` 静默退化为 `UNKNOWN`；`review_recovery` 缺少 `probe_claim` 保护。 | 已修复并验证 |
| R10 | P1 | **已复现**。按 ID 取前 200 活跃任务在持续积压下存在饿死风险。 | `claim_pending_jobs` 固定 `limit(50)` 在满配额项目前会饿死其他项目；并发调度器需游标锁与项目轮转。 | 已修复并验证 |
| R11 | P2 | **已复现**。`agents/` 顶层平铺 94 个模块。 | 盘点确认 3 个零出度纯叶模块可无损归组，ORM 与 5 条 RQ 序列化入口必须保持原路径。 | 已按范围归组并验证 |
| R12 | P2 | **已复现**。本地门禁缺少前端生产构建与生产部署契约校验。 | 补齐 `npm run build` 与 `deploy/check_production.py` 至 `scripts/quality_gate.py`，新增受控性能基准脚本。 | 已修复并验证 |
| R13 | P2 | **已复现**。`test_plans` / `test_plan_items` 仍关联历史运行与缺陷筛选。 | 确认归类为兼容保留、禁止删表，保留只读快照脚本与后续审批退役流程。 | 已评估并保留 |
| R14 | P2 | **已复现**。现行契约与历史分期文档混杂。 | 已建立 `docs/v2/current.md` 与 `docs/v2/history.md` 明确冲突裁决口径，0 死链。 | 已收敛并验证 |

## 3. 未纳入本次提交的工作区未跟踪文件说明

仓库检查时工作区存在历史个人/辅助未跟踪项（`.agents/`、`.idea/`、`data/`、`docs/pipeline-architecture.html`、`docs/platform-overview.html`、`docs/v2/superagent/SuperAgent-Implementation-Brief.docx`、`ui_feature_audit.md`），遵循「绝不重置或覆盖用户既有文件，亦不将其混入正式提交」原则，全部保持原样未纳入提交。
