# SuperAgent V2 可靠性加固与发布验证 — 发布裁决报告

## 最终发布结论

> **发布判定**：**`LOCAL READY / EXTERNAL VALIDATION PENDING`**  
> **工作分支**：`feature/v2-superagent-release-hardening`（最新代码提交 `9e90254`，文档提交随后合入）  
> **基线参照**：`feature/v2-superagent-usability-closure @ 0e2c900ed007919cb5bea6dfd12144456dd81413`（未触动 `main` 与 `rebuild/v2`）

---

## 一、门禁核验总表（Go / No-Go）

| 类别 | 门禁项 | 判定 | 佐证摘要 |
| --- | --- | --- | --- |
| 本地门禁 | **L01** V0 长会话最新页游标分页与前端竞态防护 | **PASS** | 260 条消息分页回归、422 非法游标、前端 5/5 单元测试与 Playwright 实测全通过 |
| 本地门禁 | **L02** V1 消息级幂等与 Auto 单次路由交接 | **PASS** | `client_message_id` 唯一约束、409 冲突/并发标签页、轮次快照恢复、`ValidatedRouteHandoff` 实测仅 1 次/轮 |
| 本地门禁 | **L03** V2 审批消费分离、工具回执与不确定态 | **PASS** | `approved -> executing -> executed/failed/uncertain`、同事务原子回执、崩溃续跑零重复执行、fail-closed 重验全通过 |
| 本地门禁 | **L04** V3 逐请求预算预占、Decimal 成本与行锁并发 | **PASS** | `BudgetEnforcingModel` 逐请求预留、`FOR NO KEY UPDATE` 并发零超支且零死锁、`actual_billed_cost_usd=None` 诚实区分、纯会话落库防绕过 |
| 本地门禁 | **L05** V4/V5 Playwright 浏览器验收、暗色主题修复、OCI 清理与双 RQ 进程竞争 | **PASS** | 5/5 Playwright 用例（含 `--trace=on`、计算 RGB 断言、1024/1440/1920px 零溢出与 11 张截图）、OCI 2s 超时零残留、双真实 RQ 进程竞争全部通过 |
| 本地门禁 | **L06** 全量本地工程质量门禁 `quality_gate.py` | **PASS** | **10/10 门禁全通过**（Ruff、Import Linter、循环依赖、行数/函数长度、语法、许可证、OpenAPI 一致性、前端 TS/ESLint/单测、Alembic 空库与升降级、103/103 后端全量测试含 91 表基线与定时 CI/Allure 回归） |
| 外部门禁 | **E01** 真实 LLM 供应商流式对话与用量/账单核对 | **PENDING** | 需负责人配置真实商业模型密钥在受控环境执行（见 `external-acceptance.md`） |
| 外部门禁 | **E02** 真实受控 MCP 高风险审批与不确定态对账 | **PENDING** | 需接入真实受控 MCP 服务执行端到端联调 |
| 外部门禁 | **E03** 真实长会话与弱网/多标签页断线恢复 | **PENDING** | 需在预发环境做真实网络中断与跨标签页核验 |
| 外部门禁 | **E04** 目标服务器多副本 RQ + PostgreSQL + Redis 并发压测与 `kill -9` 恢复 | **PENDING** | 需运维在目标服务器部署 2+ RQ Worker 实例执行 |
| 外部门禁 | **E05** 独立隔离宿主 OCI 沙箱实跑与既有流水线（Codeup/Cron/Allure/飞书）现场复检 | **PENDING** | 需运维确认宿主隔离部署并实测生产链路无回归 |

---

## 二、遗留风险与受控上线前置条件

1. **外部真实供应商差异风险（对应 E01/E02）**：不同模型供应商的流式分块格式、结构化输出严格度及权威计费字段返回规范各异；当前本地以 `test_double` 与真实 Pydantic AI `WrapperModel` / `DeferredToolResults` 协议栈验证，正式放量前必须完成 E01 与 E02 实测。
2. **数据库迁移窗口（对应 E04）**：本次迁移 `add_superagent_reliability_cols` 仅对现有 5 张表追加可空/带默认值列与 1 个索引（零新增表，保留 91 表基线）；在大数据量生产库上线前，建议先在预发库演练 `alembic upgrade head` 并在窗口期确认 `ix_agent_messages_session_id_id` 建索引耗时；必要时可通过 `alembic downgrade add_superagent_closure` 单步回滚。
3. **OCI 沙箱默认关闭策略（对应 E05）**：未显式配置受控不可变 `@sha256` 镜像与隔离执行宿主前，Agent 生成脚本执行保持 fail-closed（`SCRIPT_SANDBOX_UNAVAILABLE`），严禁将宿主 `/var/run/docker.sock` 暴露给 API 容器。
4. **放行建议**：
   - **合并至预发/验收分支**：**建议放行**（本地 L01–L06 100% 绿灯，架构红线、91 表基线与原有流水线回归全部通过）；
   - **正式生产上线**：**须待 E01–E05 全部在受控服务器实测通过并补签记录后方可放行**。
