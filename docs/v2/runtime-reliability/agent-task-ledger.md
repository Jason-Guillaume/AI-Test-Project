# 专项子代理任务台账（Agent Task Ledger）

[返回当前工程入口](../current.md) · [基线与发现](baseline-and-findings.md) · [测试结果](test-results.md)

## 1. 并行编排与合并顺序

严格按照计划第 3 节 Wave 0 → Wave 1/2 → Wave 3 → Wave 4 顺序推进，各专项子代理文件所有权零重叠；运行时行为改动（`ef03f39`）与纯机械包重构（`9215352`）严格拆分为独立提交；Alembic 迁移检查、OpenAPI/TS 契约重生成与最终全量门禁由 Lead 统一协调。

## 2. 分轨道任务与产出登记表

| 轨道 | 负责子代理 | 对应发现 | 主要改动文件范围 | 合并波次 | 所在提交 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| Track A | `agent-a-execution` | R03, R09, R10 | `backend/app/modules/execution/{rq_routes,rq_dispatcher,dispatch_capacity,engine,job_recovery}.py`、`backend/app/workers/rq_worker.py`、`backend/app/modules/agents/{workspace_dispatch,durable_planning,review_recovery}.py`、`backend/tests/{test_consumer_isolation,test_queue_reconciliation,test_fair_scheduling}.py` | Wave 0 → Wave 1/2 | `ef03f39` | 完成并验证 |
| Track B | `agent-b-conversation` | R04, R05 | `backend/app/modules/agents/{conversation_turn_reconnect,conversation_router,conversation_event_history,conversation_signal_bus}.py`、`frontend/src/domains/agent-workbench/{api/conversationReconnectApi,api/sseFrameParser,api/sseActivityReducer,hooks/useConversationTurnEvents}.ts` 及对应前后端测试 | Wave 0 → Wave 1/2 | `ef03f39` | 完成并验证 |
| Track C | `agent-c-pipeline` | R01, R06, R07, R08 | `backend/app/modules/automation/{runner_utils,runner,step_executor,reporters,pipeline_run_service,schedule_dispatcher,result_archiver,router,models,schemas}.py`、`backend/alembic/versions/pipeline_attempt_history.py`、`frontend/src/domains/pipelines/components/{JobLogDrawer,ScriptRunResultPanel}.tsx`、`frontend/src/shared/components/{LogViewer,logBuffer}.ts` 及对应前后端测试 | Wave 0 → Wave 1/2 | `ef03f39` | 完成并验证 |
| Track D | `agent-d-deploy` | R02 | `backend/app/core/config.py`、`backend/app/main.py`、`frontend/nginx.conf`、`docker-compose.v2.yml`、`deploy/compose.production.yml`、`deploy/check_production.py`、`deploy/env/*.env.example`、`deploy/scripts/{healthcheck,backup,rollback}.sh`、`backend/tests/test_production_readiness.py`、`docs/v2/runtime-reliability/{migration-and-rollback,server-acceptance}.md` | Wave 0 → Wave 1/2 | `ef03f39` | 完成并验证（服务器实网待验收） |
| Track E | `agent-e-governance` | R11, R13, R14 | `backend/app/modules/agents/{context/,artifacts/}`（`git mv` 3 个纯叶模块 + 同步唯一调用方）、`docs/v2/{current,history}.md`、`docs/v2/runtime-reliability/governance.md` | Wave 0 → Wave 3（运行时冻结后） | `ef03f39`（索引）+ `9215352`（纯重构） | 完成并验证 |
| Track F | `agent-f-quality` | R12, AC-01~18 | `scripts/quality_gate.py`、`scripts/benchmark_runtime_reliability.py`、受控基准测量、全量 11 项门禁与交付证据核验 | Wave 0 → Wave 1/2 → Wave 4 | `ef03f39` + Wave 4 文档提交 | 完成并验证 |
| Lead | 主控工程代理 | 契约/集成/放行 | OpenAPI (`frontend/openapi.json`) 与 TS (`frontend/src/api/schema.d.ts`) 同步、跨轨道测试冲突修正、分波次提交、最终发布判定 | 全波次 | `ef03f39`、`9215352` 及 Wave 4 交付提交 | 完成并验证 |
