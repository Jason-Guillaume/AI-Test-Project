# SuperAgent 自主执行准备进度

## 基线

- 分支起点为 `codex/superagent-runtime-remediation`，提交 `ad62c3d554fc0f5c3a5493a9750630af178ed4ba`。
- 工作区原有未跟踪内容为 `.idea/` 与 `docs/v2/superagent/SuperAgent-Implementation-Brief.docx`，本次未删除。
- 工作分支为 `feature/v2-superagent-production-readiness`。没有新增 Alembic 迁移，Head 仍是 `add_superagent_workspace_tables`。
- 继续使用已安装的 Pydantic AI Slim 2.77.0、RQ 3.0.1 和 MCP 2.3.0，没有新增依赖。
- 发布结论保持 **HOLD**。真实模型供应商、真实 MCP 和操作系统级脚本隔离没有在本轮跑通。

## 已落地行为

| 阶段 | 实现 | 仍未证明 |
| --- | --- | --- |
| S0 自动路由 | 新增 `auto`。模型给出结构化意图，服务器按角色、上下文和风险决定回答、澄清、单节点委派或后台规划。界面默认自动路由。重复 `idempotency_key` 返回原任务。计划变更必须确认，过期或重复确认返回 409。 | 真实供应商延迟和双模型并行时序 |
| S1 工具与审批 | 显式空工具范围不再回退成角色默认工具。MCP 必须已启用且属于 Agent。Worker 只挂只读 MCP。需审批的工具可进入延迟审批并保留调用哈希。 | 真实 MCP 服务调用，以及审批后的同历史续跑在真实供应商上的闭环 |
| S2 评审门禁 | 有产物的节点先进入 `review_pending`，Job 不标成功。下游只把“阶段完成且 Job 成功”视为前置完成。接受后才发布完成。 | 两个独立 RQ 进程下的评审崩溃演练 |
| S3 脚本隔离 | 不再用 `ENVIRONMENT=test` 打开发布执行。只有显式 `SCRIPT_ISOLATION_BACKEND=process_fixture` 且非生产环境才运行，并复制到独立目录。生产环境保持拒绝。 | OCI、seccomp、默认拒绝网络和宿主隔离的实测 |
| S4 预算 | 模型或显式预留会先提交占用，再执行。并发三个大额预留时只放行一个。 | 供应商账单上限、跨项目 Redis 限额，以及杀死 RQ 进程后的对账 |
| S5 产物身份 | 同一条目跨修订复用原资源。内容变化但没有显式更新时拒绝另建。常量真断言不能通过静态检查。 | 完整业务库中的文件写入中断补偿演练 |
| S6 工作台 | 发起页和侧栏默认自动路由，保留执行、先规划、直聊。接口、场景、Web 步骤、Mock 和数据模板使用领域编辑器，已入库条目锁定。 | 1024 到 2560 宽度、双主题和键盘路径的浏览器回归 |

## 验证

SuperAgent 相关后端测试 31 项通过，耗时 75.12 秒。命令和未覆盖项见 [准备测试记录](readiness-test-results.md)。
