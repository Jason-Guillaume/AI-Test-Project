# SuperAgent 准备阶段测试记录

## 环境

- 日期：2026-12-02
- Python 3.14.5，pytest 9.1.1
- Pydantic AI Slim 2.77.0，RQ 3.0.1，MCP 2.3.0
- 数据库为本地 V2 测试库 `testplatform_v2_test`，不是生产库
- 模型结果来自受控 `test_double` 或测试中替换的 FunctionModel，不是外部供应商

## 命令

```text
.venv/bin/python -m pytest tests/test_superagent_readiness.py tests/test_superagent_model_runtime.py tests/test_superagent_journeys.py tests/test_superagent_durable_dispatch.py tests/test_superagent_scripts_rag_recovery.py tests/test_superagent_security_and_governance.py -q --tb=line
```

结果：31 passed，1 warning，75.12 秒。退出码 0。

同一批测试在修复预算锁和脚本意图写入后再次覆盖了模型运行时、旅程、持久调度、脚本恢复和治理用例。

前端 `npx tsc --noEmit --pretty false --incremental false` 退出码 0。没有运行 Playwright，也没有采集新的浏览器截图。

## 本轮新增断言

| 测试 | 结果 |
| --- | --- |
| 中英文目标按模型意图回答、澄清或委派，关键词“执行”不会自行创建 Worker | 通过 |
| 相同幂等键返回同一任务 | 通过 |
| 计划变更重复确认返回 409 | 通过 |
| 评审暂停时下游保持排队，任务不提前结束；放开后两个节点各完成一次 | 通过 |
| 三个并发预留竞争 5000 额度时，一个完成，两个返回预算不足 | 通过 |
| 显式空工具范围为空；只读 MCP 必须带 `readOnlyHint` | 通过 |
| 隐藏常量真断言被拒绝；跨修订条目复用原身份 | 通过 |
| 未配置隔离后端时脚本执行关闭 | 通过 |

## 未执行

- 真实模型供应商的延迟、并行和追踪
- 已配置的真实 MCP 服务
- 两个独立 RQ 消费者以及进程杀死后的恢复
- 供应商账单和跨项目 Redis 限额
- 操作系统级文件系统、网络、seccomp 和资源限制探针
- 1024、1440、1920、2560 宽度与双主题的浏览器旅程
