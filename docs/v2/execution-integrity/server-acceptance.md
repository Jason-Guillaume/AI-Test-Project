# AI-Test V2 服务端验收清单（Server Acceptance Pending）

> 本文档严格区分**已完成并通过的本地受控验收（LOCAL READY）**与**必须由部署负责人在目标测试/预发服务器上完成的外部集成验收（SERVER ACCEPTANCE PENDING）**。未在真实目标服务器执行的外部项均诚实标注为 `NOT TESTED`，绝不以本地受控桩充当线上实测。

---

## 1. 待目标服务器实测验收项

| 编号 | 验收维度 | 目标服务器验证步骤 | 当前状态 | 说明 |
|---|---|---|---|---|
| **SA-01** | 生产/测试库真实升级演练 | 在目标服务器克隆库上执行 `pg_dump` → 唯一键前置排查 SQL → `alembic upgrade head` → 校验 `add_execution_integrity (head)` 与历史业务数据零损失 | `NOT TESTED` | 需使用目标环境真实历史数据快照 |
| **SA-02** | 真实 Codeup / Git 仓库多流水线采集 | 绑定真实 Codeup 仓库并配置 `smoke` 与 `full` 两条定时/手工本地流水线，验证两流水线汇聚为单一 `repo:<id>` 逻辑资产且历史双运行可追溯 | `NOT TESTED` | 本地无真实 Codeup 凭据与仓库网络 |
| **SA-03** | 真实飞书群卡片通知与资产同步隔离 | 配置真实飞书 Webhook，运行含 JUnit + Allure 双输出的流水线，验证 Allure 2 报告可打开、飞书卡片成功送达，且即使资产同步出现异常也不阻断卡片投递 | `NOT TESTED` | 本地不触碰真实飞书群 Webhook |
| **SA-04** | 真实容器化部署与 RQ Worker 并发压力 | 在真实 Docker Compose / 多 Worker RQ 进程拓扑下，验证并发启动 `case-run`、并发手工完结与并发导入 CI 结果无死锁、无重复报告、无 500 | `NOT TESTED` | 本地已用真实 PostgreSQL + 多线程 `threading.Barrier` 验证锁序与唯一索引，但多容器 RQ 拓扑需服务端复验 |
| **SA-05** | 跨浏览器兼容性（Firefox / WebKit） | 在安装 Firefox 与 WebKit 浏览器引擎的验收机上复跑 `01–09` 关键用户旅程，核验深浅主题、附件上传下载与 1024px/1440px 布局 | `NOT TESTED` | 本地仅预装 Chromium 二进制（无 Firefox/WebKit 二进制） |
| **SA-06** | 遗留 `pipeline:<id>` 存量资产归并演练 | 对目标服务器已有的历史 `pipeline:<id>` 资产先跑 `reconcile-legacy?dry_run=true` 审核报告，确认无误后执行 `dry_run=false` 并核对历史执行记录 | `NOT TESTED` | 依赖目标服务器存量历史资产 |
| **SA-07** | 真实 LLM 供应商连通性与 SuperAgent 联调 | 在配置真实模型凭据的目标环境验证 SuperAgent 助手与 RAG 知识库检索（同时确认无 Token 配额/模型单价拦截） | `NOT TESTED` | 本地受控回归已验证 `fd140be` 与 RAG 越权拒绝 |

---

## 2. 服务端验收签核标准
全部 SA-01 ~ SA-07 在目标预发/测试环境完成实测并记录实测 Run ID、日志与截图后，方可由发布负责人将状态从 **`LOCAL READY / SERVER ACCEPTANCE PENDING`** 升级为 **`PRODUCTION RELEASE APPROVED`**。
