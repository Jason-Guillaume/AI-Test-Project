# SuperAgent V2 整改测试记录

验收环境为本机隔离 PostgreSQL 16、Redis 7 和 Chromium。使用测试环境生成的数据与受控模型响应。

## 可复现命令

- `python3 scripts/quality_gate.py` 运行完整仓库门禁。默认测试库为 `testplatform_v2_test`，命令会重建该测试库的公共 Schema。
- `cd backend && .venv/bin/python -m pytest -q tests/test_superagent_model_runtime.py tests/test_superagent_durable_dispatch.py` 复验模型请求、草稿、流式响应和实际 Redis/RQ 投递。RQ 测试默认使用本机 Redis 的 14 号逻辑库和本轮新建的队列。
- `cd frontend && npm run build` 生成生产构建。
- `cd frontend && npm run test:e2e -- superagent-remediation.spec.ts` 复验 Chromium 旅程。令 `E2E_BASE_URL` 指向隔离前端并通过 `E2E_ADMIN_PASSWORD` 传递测试管理员密码。可设置 `E2E_SCREENSHOT_DIR` 保存截图。

## 本地门禁结果

提交前的 `python3 scripts/quality_gate.py` 全部 10 项通过。后端 pytest 通过 68 项，耗时 165.60 秒，保留一条现有 Starlette/AnyIO 弃用提示。Alembic 空库初始化、降级和重新升级通过。前端 Vite 生产构建通过。

全量回归暴露旧会话取消标记影响 Worker 工具调用的问题。已隔离两者并补测，最后一轮完整门禁通过。

## 浏览器回归

全量浏览器首轮通过 7 项，既有 V2 业务旅程因查找已迁移的导航「测试资产」而失败。更新该旅程沿当前测试用例、需求与 SuperAgent 导航执行后，原路径的业务断言全部通过。两条整改浏览器旅程另外独立运行通过，包含用例步骤和断言编辑、选择从保存前延续到新修订、单条入库并从业务 API 复核。

## 分层证据

| 层级 | 已核验范围 |
| --- | --- |
| Tier 1 | Pydantic AI `FunctionModel` 记录真实 SDK 请求和可控输出，验证不同模型回答、三类计划、环路拒绝、工具调用和结构化产物。 |
| Tier 2 | FastAPI、独立 PostgreSQL、Redis/RQ、真实本机 HTTP 及 Chromium 连接验证。RQ 测试通过 `SimpleWorker` 消费持久队列，并通过过期试次模拟丢失投递。 |
| Tier 3 | 待获得授权真实模型、MCP 配置与隔离脚本执行环境。 |

## 测试旅程

| 旅程 | 当前证据 |
| --- | --- |
| A1 协调 | 受控模型返回两种回答并接收历史。独立 Worker 仍在模型调用时可以查询进度。SSE 记录首片与持久化完成事件，控制确认拒绝重放。 |
| A2 规划 | 三个目标生成三类 DAG，包括一个英文并行目标。循环被重复修复拒绝，保留手工计划和计划版本控制。 |
| A3 Worker | 原生工具调用读取真实接口契约并将结果送回模型。工作台 Worker 的 MCP 和有副作用工具续跑仍缺。 |
| A4 上下文 | 受控请求记录 201 与 204 的接口契约内容及知识片段。跨项目资产和 RAG 隔离继续由现有回归覆盖。 |
| A5 草稿与脚本 | 用例草稿从模型输出到选择性入库，经浏览器复核。脚本从模型输出写入授权测试工作区，在本机 HTTP 夹具上执行，正确断言通过，故意改错后退出码 1。 |
| A6 执行恢复 | Redis/RQ 领取、丢失投递重领、依赖节点和重复令牌拦截。未进行进程杀死和多副本压力测试。 |
| A7 安全 | 越权、敏感内容脱敏和重复操作回归。非测试环境无脚本沙箱时拒绝执行，实际操作系统隔离仍缺。 |
| A8 界面 | 模型覆盖、会话恢复和用例步骤、断言与部分提交有浏览器证据。现有主题、共享报告与权限检查通过。 |

## 新采集的浏览器截图

| 截图 | 内容 |
| --- | --- |
| [任务发起页](screenshots/remediation/composer-model-selection.png) | 1440 像素宽度下展开高级模型选择，显式选用测试协调模型 |
| [工作台](screenshots/remediation/supervisor-conversation-1440.png) | 1440 像素宽度下刷新后恢复两个对话轮次 |
| [窄屏工作台](screenshots/remediation/supervisor-conversation-1024.png) | 1024 像素宽度下恢复会话，无横向页面溢出 |
| [用例产物审核](screenshots/remediation/case-artifact-review.png) | 1440 像素宽度下修改选中条目的步骤和预期状态码 |

浏览器旅程同时检查 1920 和 2560 像素宽度。原设计目录在当前树中缺失，本轮延用 [仓库原型](prototype/index.html) 和已有参考截图。


## 性能证据边界

受控模型验收让一个 Worker 等待释放信号，同时完成 Supervisor 请求，随后确认 Worker 仍在运行并可正常完成。首片指标来自实际 SDK 流式结果。基线内的线程池串并行样本继续用于回归，Redis/RQ 生产队列吞吐与真实供应商延迟仍需用相同负载采样。
