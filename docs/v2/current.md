# V2 当前工程入口

本页用于定位现行契约。先核对工作分支和提交，再查看[运行可靠性验收目录](runtime-reliability/)中的发布判定、测试结果与服务器交接。只有与候选提交匹配的结果可用于放行。[历史索引](history.md)保留先前版本证据。

| 任务 | 入口与判定依据 |
| --- | --- |
| 开发与评审 | [仓库规则](../../AGENTS.md)、[编码规范](../coding-conventions.md)、[模块所有权](architecture-contracts.md)、[依赖台账](../source-migration-matrix.md)、[许可证](../../THIRD_PARTY_NOTICES.md) |
| 平台架构与接口 | [公共契约](../../backend/app/core/contracts.py)、[路由注册](../../backend/app/main.py)、[OpenAPI](../../frontend/openapi.json)、[生成的客户端类型](../../frontend/src/api/schema.d.ts) |
| 测试业务与报告 | [业务对象](business-workflow-closure/product-model.md)、[操作指南](user-guide.md)、[测试证据](execution-integrity/evidence-contract.md)、[前端设计规范](frontend-design-system.md) |
| Agent | [产品架构](superagent/product-architecture.md)、[上下文](superagent/context-contract.md)、[审批](superagent/human-in-the-loop.md)、[权限](superagent/permission-matrix.md)、[运行入口及旧表](runtime-reliability/governance.md) |
| 运行与部署 | [开发 Compose](../../docker-compose.v2.yml)、[队列路由](../../backend/app/modules/execution/rq_routes.py)、[Worker](../../backend/app/workers/rq_worker.py)、[迁移链](../../backend/alembic/versions/)、[本次发布材料](runtime-reliability/) |
| 安全与回归 | [登录鉴权](../../backend/app/core/auth_deps.py)、[项目授权](../../backend/app/core/deps.py)、[受控存储](../../backend/app/core/storage.py)、[本地门禁](../../scripts/quality_gate.py)、[浏览器测试](../../frontend/e2e/) |

## 新旧说明发生冲突时

- 生产配置以本次服务器交接及部署清单为准。原开发启动示例中的默认密钥、端口与单消费者数量不能作为生产配置。服务健康、队列排空、存储和数据库恢复须分别验证。
- 规划、协作节点和评审使用 `atp_agent`，普通执行走 `atp_pipeline`，知识索引和重建使用 `atp_background`。Web 任务可单独配置队列。保留 `atp_execution` 消费直到旧作业、延迟重试与待恢复作业均已核清。单进程轮询只提供兼容消费，实际并行需要分配多个物理消费者。
- 原生流水线由平台本地执行。仓库门禁独立运行，使用显式隔离的 PostgreSQL 和 Redis 测试地址，测试会重建测试库的 public 模式。提交前从根目录执行 `python3 scripts/quality_gate.py`。
- 会话重连按持久事件 ID 前进，快照上界、临时文本和心跳不提交游标。历史单页最多 500 个事件，轮次向前翻页使用 `before_turn_id`。详见[历史查询](../../backend/app/modules/agents/conversation_event_history.py)和[重连实现](../../backend/app/modules/agents/conversation_turn_reconnect.py)。
- 流水线日志分页、订阅和下载可用 `attempt` 选择尝试，默认使用步骤当前日志。偏移按文件字节计算，切换尝试重新定位。Job 成功且测试结算证据缺失时，未完成的 TestRun 记为 `incomplete`。详见[收口逻辑](../../backend/app/modules/automation/schedule_dispatcher.py)。
- 新执行范围使用执行集。旧计划仍关联历史运行和缺陷，不能据旧界面下线记录推断可以删表。
