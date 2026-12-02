# SuperAgent 协作工作空间已知限制、验证缺口与后续演进建议

## 准备阶段

发布结论仍是 HOLD。自动路由、评审门禁和任务预算预留已有受控测试。真实模型供应商、真实 MCP、RQ 进程杀死恢复，以及操作系统级脚本隔离没有实测。进程夹具 `process_fixture` 只复制脚本到独立目录，不能当作生产沙箱。详见 [准备发布结论](readiness-release.md)。

## 本轮整改

本轮使用独立 RQ 调度器。真实供应商联调、跨进程故障测试、协作 MCP 审批续跑和 Python 操作系统级隔离仍属发布门禁。

> 以下为整改前基线记录。本文坚持诚实透明原则，明确记录受环境/凭据约束未能覆盖的外部实测边界、既有环境限制以及面向生产高可用部署的后续演进项。

---

## 1. 环境与凭据导致的未实测项（诚实披露）

| 项 | 当前状态 | 说明与补偿验证方式 | 生产接入前操作 |
| --- | --- | --- | --- |
| **外部真实 LLM 厂商端到端调用**（OpenAI / Anthropic / OpenAI-Compatible） | 未执行真实外网调用 | 宿主机未注入 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` 等外部凭据。当前已通过 `pydantic-ai-slim` 真实构建器、3 项能力探测接口（`POST /models/{id}/probe`）、受控 `provider="test_double"` 与协议层 `rate_limit`/`timeout`/`connection_error` 故障注入完整验证路由、降级、重试与 Token/成本区分逻辑。 | 部署后在「AI 能力中心 → 模型中心」录入真实 API Key，先点击「探针检测」验证对话/JSON/工具调用三项能力，再设为角色默认模型。 |
| **外部真实 MCP Server 网络联调** | 未连接外部第三方 MCP | 已完整实现 MCP 配置 CRUD、连接探测、工具清单同步、服务级与单工具级独立开关（`/mcp-servers/{id}/tools/toggle`）、SSRF 防护与执行审计；受网络与凭据边界限制未连外网真实 MCP 服务。 | 在授权内网或受控外网白名单（`OUTBOUND_ALLOWED_HOSTS`）配置目标 MCP 后执行一次探测与工具同步。 |
| **独立 Langfuse 外部遥测上报** | 未连外部实例 | 宿主机未配置 `LANGFUSE_*` 凭据；平台内建完整的全链路 Trace（`superagent_events` + `superagent_worker_runs` + `tool_execution_logs` + `/projects/{pid}/ai-traces` 与前端「AI 观测 Trace」Tab）已可独立满足观测需求。 | 如需接入外部 Langfuse，按部署文档注入 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST`。 |

---

## 2. 原始设计输入目录缺失补偿说明

- 仓库初始基线 `830a0c8` 不含本地 `docs/design/superagent/` 目录，宿主机全盘检索亦不存在 `AI-Test-V2-SuperAgent-Design.zip`（详见 [development-progress.md](./development-progress.md) 第 2 节）。
- 补偿措施：完整吸收任务书内嵌 15 张视觉参考图语义，在 P1 产出可交互 HTML 原型 [prototype/index.html](./prototype/index.html)（38 个视图）与 28 张 Playwright 参考设计图（`docs/v2/superagent/screenshots/reference/`），并在 P8 采集 32 张真实应用实机截图（`docs/v2/superagent/screenshots/actual/`）完成视觉对齐。

---

## 3. 架构边界与后续生产演进建议

1. **多进程/多副本分布式调度锁**：
   - 当前 `dag_scheduler.py` 基于进程内 `ThreadPoolExecutor` 与进程级 `_SCHEDULER_LOCK` 调度并发波次，配合 PostgreSQL 持久化状态与租约恢复（`/superagent/recover`）已完全满足单副本模块化单体与本地自动化交付场景。
   - 若未来需要水平扩展多个后端 API 副本并行调度同一项目任务，建议增加基于 Redis Redlock 或 PostgreSQL `pg_advisory_lock` 的任务级租约协调层，并将长耗时 Worker 进一步下沉至 RQ Worker 进程池执行。
2. **容器化镜像重新构建**：
   - 宿主机既有的 `docker-compose.v2.yml` 容器（`atp-v2-backend`/`atp-v2-frontend`）运行的是升级前的旧镜像快照；切至本分支交付部署时需执行 `docker compose -f docker-compose.v2.yml up -d --build` 并运行 `alembic upgrade head` 使新代码与 85 张表生效。
3. **前端生产包体积进一步细化拆包**：
   - 当前 Vite 生产构建已将 React/Router/Query/XYFlow/Monaco/ECharts 分离为独立 vendor chunk（主构建耗时 861ms），其中 `vendor-echarts` 为 `533.58 kB (gzip 180.37 kB)`。后续如需进一步压低首屏/分析页传输体积，可将 ECharts 改为按图表类型（折线图/柱状图）按需引入。
4. **脚本工作区多语言运行时扩展**：
   - 当前受控脚本运行器（`automation/script_runner.py`）默认支持 Python `pytest` 与受控子进程执行（禁止 `shell=True`、强校验白名单根目录与禁止敏感文件写入）。后续可按同契约平滑扩展受控 `vitest`/`playwright` 单脚本命令白名单。
