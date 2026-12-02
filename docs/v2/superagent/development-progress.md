# SuperAgent 工作空间研发进度与基线台账

## 1. 仓库基线快照（P0 初始状态）

| 基线项 | 实测记录 |
| --- | --- |
| 源分支 | `rebuild/v2`（跟踪 `origin/rebuild/v2`） |
| 源提交 SHA | `830a0c83756904226e7b7ceb45a8077fd2eddc02`（`重构双空间前端视觉与业务工作区`） |
| 开发工作分支 | `feature/v2-superagent-workspace`（从 `rebuild/v2` 切出并完整保留原有工作树改动） |
| 初始工作树已有改动 | 29 个已修改文件（+247 / -239 行）+ 1 个未跟踪 brief 文件 `docs/v2/superagent/SuperAgent-Implementation-Brief.docx`（原样保留） |
| Alembic 迁移演进 | 基线 `drop_ai_evaluation_tables`（75 表） → 交付 Head `add_superagent_workspace_tables`（**85 表**，单一 Head 双向可逆） |
| 后端依赖环境 | Python `3.14.5`；`pydantic-ai-slim 2.77.0`（零 LangGraph）、`mcp 2.3.0`、`fastapi 0.141.1`、`sqlalchemy 2.0.54`、`alembic 1.20.0`、`rq 3.0.1`、`playwright 1.64.0`、`pytest 9.1.1` |
| 前端依赖环境 | Node `v24.21.0` / npm `11.19.0`；`react 18.3.1`、`antd 5.29.3`、`@ant-design/pro-components`、`@ant-design/x 1.5.0`、`react-resizable-panels 2.1.9`、`@xyflow/react ^13.0.3`、`monaco-editor 0.58.0`、`echarts ^6.1.0` |
| 外部 LLM 凭据现状 | 宿主机未配置 `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `LANGFUSE_*`；本轮验收以 `provider="test_double"` 与协议故障注入完成验证，外部厂商联调作为凭据缺失缺口显式记录于 `known-issues.md` |

---

## 2. 设计资产输入核验与缺失日志

| 预期路径（相对仓库根） | 核验结果 | 补偿落盘结果 |
| --- | --- | --- |
| `docs/design/superagent/{DEVELOPMENT.md,README.txt,design-plan.html,prototype.html}` | **本地缺失**（全盘检索亦无 `AI-Test-V2-SuperAgent-Design.zip`） | 已完整吸收任务书内嵌 15 张视觉参考图，并在 P1 交付 12 份架构契约文档与 38 视图交互原型 `docs/v2/superagent/prototype/index.html` |
| `docs/design/superagent/screens/*.png` | **本地目录缺失；任务书内嵌 15 张 PNG 已吸收** | 已通过 Playwright 为全部缺失路由与关键状态生成 28 张参考截图至 `docs/v2/superagent/screenshots/reference/`，并在 P8 生成 32 张实机截图至 `docs/v2/superagent/screenshots/actual/` |

---

## 3. 分阶段实施进度与提交台账（P0–P8 全部达成）

| 阶段 | 目标摘要 | 状态 | 阶段提交 ID | 实证摘要 |
| --- | --- | --- | --- | --- |
| **P0** | 基线快照、UI→存储全量能力审计、设计资产核验、39 项上游开源合规调研 | **已完成** | `ce49402` | 6 份审计与矩阵文档落盘，修正 3 处上游仓库规范路径并核验原始 LICENSE |
| **P1** | 12 份冻结架构契约、38 视图交互原型与 28 张参考截图、导航/Token/`PageContext`/`ArtifactRegistry`/`SuperAgentPanel` 骨架与 P0 缺陷修复 | **已完成** | `ce49402` | 12 份契约文档 + 28 张参考图 + 双空间导航与设计系统升级落地 |
| **P2** | 后端 SuperAgent 运行时（21 模块）+ Alembic 迁移 `add_superagent_workspace_tables`（85 表）+ 8 大业务域工作区增强 + OpenAPI 304 路径同步 | **已完成** | `ce49402` | 质量门禁 10/10 PASS，修复 `conftest` 死锁与跨租户恢复泄漏 |
| **P3** | SuperAgent 三栏协作工作台、持久化 SSE 游标续传、React Flow 计划 DAG、非阻塞 Supervisor 对话、`PageContext` 透传与持久化 Inbox | **已完成** | `7106c2d` | 25 个 SuperAgent 前端接口全对接，刷新游标对账恢复实机验证通过 |
| **P4** | 全业务工作区共享编辑器集成（真实多文件 Monaco 脚本工作区、用例版本 Diff、Mock 干跑试跑、数据工厂模板预览与生产保护） | **已完成** | `7106c2d` | 实机运行 `tests/test_order_flow.py` 返回 `2 passed` 并溯源至 TestRun/Report |
| **P5** | `ArtifactRegistry` 草稿编辑、乐观锁防覆盖、AI 独立建议 Diff、字段/条目级选择性采纳与幂等业务入库 | **已完成** | `7106c2d` | 409 并发冲突拦截、部分勾选批准与二次提交幂等复用全通过 |
| **P6** | 我的任务中心、6 类 AI 能力全生命周期治理、项目 `owner` 自主治理与项目设置「AI 观测 Trace」 | **已完成** | `7106c2d` | 6 类资源全版本/复制/回滚/调试与全链路 Trace 均经 API 与浏览器验证 |
| **P7** | 7 条验收旅程 + 纵深安全/脱敏/熔断测试、5 轮并发 vs 串行性能基准、全量 10/10 质量门禁 | **已完成** | `7106c2d` | 60 passed pytest；并发 326.5ms vs 串行 794.5ms（2.43x 端到端加速）；修复内联密钥脱敏与草稿非空列更新缺陷 |
| **P8** | 实机前后端 Playwright 全链路验收（29/29 PASS、32 张实景截图、1024px 窄屏与 AntD 警告清零）、完整交付文档与项目手册更新 | **已完成** | *最终交付提交* | 32 张实景截图归档，`test-plan.md`/`test-results.md`/`known-issues.md`/`final-delivery.md` 与 `README.md`/`frontend/AGENTS.md` 同步完成 |

---

## 4. 关键缺陷发现与根治日志

1. **基线死锁（P0 -> P2）**：`conftest.py` `TRUNCATE TABLE` 与 `execution_engine._pool` 后台连接产生 `DeadlockDetected` → 新增 `ExecutionEngine.wait_idle()` 与 `TaskOrchestrator.wait_all_idle()` 彻底根治。
2. **软删接口同路径重建冲突（P0 -> P2）**：将 `api_definitions` 唯一索引升级为部分唯一索引 `WHERE deleted_at IS NULL` 并接入统一回收站。
3. **`api_definition` 草稿模板缺失导致首轮误返修（P7）**：在 `worker_helpers.py` 补齐 `_build_api_draft`，消除 `api_analyst` 返修覆盖首轮并发时间窗的问题。
4. **草稿更新既有资产触发非空约束异常（P7）**：在 `artifact_committers.py` 引入 `_pick_defined` 过滤 `None`，避免 Pydantic `exclude_unset` 失效。
5. **自由文本内联凭据脱敏缺口（P7）**：在 `backend/app/core/redaction.py` 增加 `redact_sensitive_text` 正则脱敏，阻断 `sk-...`/`Bearer ...`/`api_key=...` 明文落入事件与审计表。
6. **1024×768 窄屏顶部栏 34px 溢出与 AntD 5 废弃警告（P8）**：在 `frontend/src/index.css` 增加 `<= 1180px` 响应式收敛，升级全仓 29 处 `destroyOnClose` 为 `destroyOnHidden` 并修复 `Descriptions` 响应式列对齐。
