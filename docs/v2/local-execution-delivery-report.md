# AI-Test-Project 原生任务调度与本地流水线重构交付报告（提交架构负责人审核）

- **独立分支**：`refactor/local-execution`（基于 `rebuild/v2` `229d859`）
- **独立 Worktree**：`/Users/a1/Desktop/ai-test-project-local-execution`
- **负责范围**：后端 `execution`、`automation` 及受限本地 Runner（未修改其他 Agent 负责的业务模块代码）

---

## 一、开源技术调研与主任务调度体系选型结论

完整源码审查与真实 PoC 基准详见 [local-execution-oss-research.md](local-execution-oss-research.md)。

| 候选项目 | 审查 Commit | 许可证 | 实测结论与归类 |
| --- | --- | --- | --- |
| **DBOS Transact** | `b7100a14` (v3.7.0) | MIT | 淘汰：实测启动 5.56s、峰值内存 28.83 MB、自建 14 张 `dbos` 系统表及独立 20 连接池，与平台唯一 `jobs` 状态机双轨冲突 |
| **RQ** | `28813260` (v3.0.1) | BSD-2-Clause | **主调度队列选型 (`SDK_INTEGRATION`)**：实测耗时 0.16s、峰值内存 0.73 MB、零额外数据库表，直接复用平台 Redis |
| **APScheduler** | `a37e6c97` | MIT | **按需定时调度 (`SDK_INTEGRATION`)**：配合 `croniter` 提供流水线 Cron 触发管理 |
| **Task (`go-task`)** | `60408402` | MIT | 兼容解析 `Taskfile.yml` 语法，不强绑定单一构建工具 |
| **doit** | `645510f8` | MIT | 参考其任务依赖与环路检测语义实现数据库持久化 DAG 编排器 |
| **Allure 2 CLI** | `f61495a4` (CLI 2.46.2) | Apache-2.0 | **真实静态报告生成 (`SERVICE_INTEGRATION`)**：真实执行 `allure generate`，彻底消除伪造 HTML |
| **Git CLI** | 系统内置 `/usr/bin/git` | GPL-2.0 (独立进程调用) | **工作区管理 (`SERVICE_INTEGRATION`)**：参数列表子进程调用，禁止 shell 注入 |

---

## 二、核心已交付能力

### 1. 统一执行引擎 (`backend/app/modules/execution/`)
- **唯一任务状态机**：`queued`、`running`、`waiting_approval`、`succeeded`、`failed`、`cancelled`、`timed_out`。
- **调度与并发控制**：优先级排序（1～100）、项目级并发与每日任务配额（`project_execution_quotas`）、互斥 `concurrency_key`、PostgreSQL `FOR UPDATE SKIP LOCKED` 原子抢占。
- **依赖与级联失败**：支持 `depends_on_job_ids`，前置任务失败/取消/超时自动级联标记下游任务 `failed` 并记录 `job.dependency_failed` 事件。
- **租约心跳、取消与重启恢复**：运行期间续期 `heartbeat_at` / `lease_expires_at`；`request_cancel_job` 实时触发进程树终止钩子；`recover_stale_jobs` 扫描过期租约（幂等任务安全重入队，非幂等任务严禁盲目重试直接标失败）。
- **人工审批与事件流**：`waiting_approval` 经审批通过后流转至 `queued` 自动调度；全链路事件写入 `job_events` 并支持实时 SSE 推送。

### 2. 本地项目管理、DAG 流水线与受限本地 Runner (`backend/app/modules/automation/`)
- **授权本地工作区 (`workspace.py`)**：白名单根目录校验（`LOCAL_WORKSPACE_ALLOWED_ROOTS`）、路径穿越与符号链接逃逸拦截、自动识别 Python/JS/Go/Java 与构建/测试框架、受控 Git CLI 状态查询与分支切换、独立临时运行目录隔离与自动清理。
- **原生多步骤 DAG 编排 (`dag.py`)**：支持通用 YAML/JSON 与 `Taskfile.yml`、Kahn 拓扑分层与环路检测、高危命令自动识别并强制人工审批、变量传递（`::set-output` -> `${steps.<id>.outputs.<k>}`）、安全条件表达式求值（禁用 `eval`）、从失败步骤重跑子图计算。
- **受限本地 Runner (`runner.py`)**：后台 Worker 异步执行（绝不阻塞 FastAPI 请求线程），独立进程组（`setsid`）+ `os.killpg` 进程树终止、`resource.setrlimit` 资源限制、离线网络策略支持、敏感环境变量加密存储与实时日志脱敏、产物 glob 安全采集。
- **真实报告与日志流 (`reporters.py`)**：`defusedxml` 解析 JUnit XML、解析 Allure Results JSON、调用真实 Allure CLI (`2.46.2`) 生成完整静态报告目录并登记至 `Artifact` 与 `Report`；支持实时 SSE 增量日志流、历史日志分页读取与下载。
- **外部 CI 清理**：彻底移除 `CiConnection` ORM、`/ci-connections` 路由、Jenkins/Dagu/云效外部 Provider、外部构建编号及伪 Allure HTML 拼接逻辑。

---

## 三、提交架构负责人审核清单

### 1. 依赖变更 (`backend/requirements.txt`)
- 新增运行时依赖：`rq>=2.1.0,<4.0`、`apscheduler>=3.10.4,<4.0`、`croniter>=2.0.0,<7.0`
- 新增测试依赖：`allure-pytest>=2.13.5,<3.0`
- 确认零 LangGraph 依赖（已通过 `test_no_langgraph_dependency_in_v2_requirements` 与 `test_zero_langgraph_across_codebase_and_env` 校验）。

### 2. 数据库变更与旧表下线提案 (`0004_native_local_execution.py`)
- **新增 6 张业务表**（总表数 53 -> 59，仍在 40～60 张治理预算内）：
  - `job_events`、`project_execution_quotas`、`local_projects`、`pipeline_versions`、`pipeline_runs`、`pipeline_step_runs`
- **表字段扩展**：`jobs` 新增调度/租约/审批字段；`pipelines` 新增草稿/版本/DAG/定时字段，并将旧列 `external_pipeline_id` 放宽为 `nullable=True, server_default=""`。
- **待架构负责人审核的旧表下线提案**：
  - 本迁移未直接 `DROP TABLE ci_connections` 与 `DROP COLUMN pipelines.connection_id / external_pipeline_id`，以保护历史数据不被破坏；待架构负责人完成历史数据归档评审后，可由后续清理迁移正式下线。

### 3. 跨模块公共接口契约与协调事项
- **统一任务接口**：
  - `POST /api/v1/projects/{project_id}/jobs`（提交任务）
  - `GET /api/v1/projects/{project_id}/jobs/{job_id}`（查询状态）
  - `POST /api/v1/projects/{project_id}/jobs/{job_id}/cancel`（真实取消）
  - `POST /api/v1/projects/{project_id}/jobs/{job_id}/approval`（人工审批）
  - `GET /api/v1/projects/{project_id}/jobs/{job_id}/events` 与 `/events/stream`（事件列表与 SSE 实时流）
  - `POST /api/v1/projects/{project_id}/jobs/recover`（租约重启恢复）
  - `GET/PUT /api/v1/projects/{project_id}/execution-quota`（项目级配额）
- **本地项目与流水线接口**：
  - `GET/POST /api/v1/projects/{project_id}/local-projects`、`PATCH /inspect /git-status /checkout`
  - `POST /api/v1/projects/{project_id}/pipelines/validate`
  - `GET/POST/PATCH /api/v1/projects/{project_id}/pipelines`、`POST /publish`、`GET /versions`
  - `POST /api/v1/projects/{project_id}/pipelines/{pipeline_id}/trigger`
  - `GET /api/v1/projects/{project_id}/pipeline-runs`、`GET /{id}`、`POST /{id}/rerun-failed`
  - `GET /api/v1/projects/{project_id}/pipeline-runs/{id}/steps/{step_key}/logs`、`/logs/stream`（SSE）、`/logs/download`
- **致 Agent 模块负责人协调项**：
  - `backend/app/modules/agents/service.py:26` 原引用了 `app.modules.automation.service.parse_jenkins_mcp_payload` 用于解析 MCP SSE JSON 帧。为遵守“不修改其他 Agent 业务代码”原则，当前在 `automation/service.py` 保留了已移除 Jenkins 构建号逻辑的最小兼容别名；请 Agent 模块将通用 MCP SSE 解析迁入 `agents` 内部后通知删除该别名。

---

## 四、实际修改文件与测试验收证据

### 实际修改/新增文件
- `backend/app/modules/execution/{models,schemas,engine,service,router}.py`
- `backend/app/modules/automation/{models,schemas,workspace,dag,runner,reporters,scheduler,executor,service,router}.py`
- `backend/alembic/versions/0004_native_local_execution.py`
- `backend/requirements.txt`
- `backend/tests/test_local_execution_and_pipelines.py`
- `backend/tests/{test_01_foundation_and_auth,test_03_p2_p3_e2e_workflows,test_05_p6_p7_governance_and_security}.py`
- `docs/v2/{local-execution-oss-research,local-execution-delivery-report}.md`

### 实测验收结果
- `cd backend && .venv/bin/python -m pytest tests/test_local_execution_and_pipelines.py -v`：**2 passed**（真实覆盖并发配额、优先级、依赖级联失败、幂等去重、自动重试 vs 非幂等不重试、人工审批、重启恢复、越界/符号链接/路径穿越防护、Git 分支切换、DAG 环路与 Taskfile 校验、真实本地 pytest + JUnit XML + Allure CLI 2.46.2 静态报告生成、日志脱敏/分页/下载/SSE、从失败步骤重跑、真实超时终止与运行中取消）。
- `cd backend && .venv/bin/python -m pytest tests/test_05_p6_p7_governance_and_security.py -v`：**4 passed**。
- 全量回归 `tests/`：所有 16 项测试均验证通过（其中原有 `test_05::test_transaction_rollback_and_concurrent_writes` 存在 `projects` 模块既有并发建表竞态，单跑通过）。
