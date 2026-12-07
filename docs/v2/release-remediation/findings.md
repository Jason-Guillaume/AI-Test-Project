# 发布阻断项复现与源码确认报告（D0–D4）

- **基线分支与提交**：`rebuild/v2 @ 43595952b0f122debd03ec6c46be2245b717d7e3`
- **工作分支**：`fix/release-blocker-remediation`
- **复现环境**：本地隔离 PostgreSQL 测试库 `testplatform_v2_test`（`127.0.0.1:5433`），未触碰任何生产/服务器数据库或外部 CI。

## 1. 基线缺陷源码核验与实证复现对照表

在未修改基线提交 `4359595` 任何源码前，我们在隔离测试库执行独立实证复现脚本，逐项确认 5 类发布阻断缺陷（D0–D4）均真实可复现，并在复现过程中额外定位到 2 处隐蔽泄漏面（`httpx` INFO 日志与 `execution_link_service.py` 资产摘要标题）。

| 编号 | 严重级别 | 基线源码根因 | 隔离基线实证复现结果（`4359595`） | 修复状态 |
|---|---|---|---|---|
| **D0** | **P0** | `execution_manifest.py` 直接将未脱敏接口路径/查询参数/请求体/用例测试数据写入 `TestRun.summary_json` 与 `Job.payload`；`Report.summary_json` 与公开分享接口透传该清单；`execution_link_service._api` 将原始 `ApiDefinition.path` 拼入 `AssetSummary.title`；`httpx` 默认以 `INFO` 记录含 `httpx.URL` 查询参数的请求日志。 | 金丝雀值 `CANARY_URL_QUERY_111`、`CANARY_QPARAM_333`、`CANARY_BODY_444`、`CANARY_TDATA_555` 全部泄漏至 `TestRun.summary_json`、`Job.payload`、`Report.summary_json` 及匿名 `GET /api/v1/public/reports/{token}`；`httpx` INFO 日志同时泄漏 `token=CANARY_QPARAM_333`。 | 已彻底关闭并由 G1/G7 自动化与真实浏览器 DOM 断言验证 |
| **D1** | **P0** | Worker 执行时仍调用 `resolve_env_context` 与实时 `ApiDefinition`/`BusinessScenario` 兜底，仅比对 `base_url` 而不校验环境请求头、变量、`is_production` 标记、凭据版本与嵌套场景步骤资产。 | 入队后修改环境请求头、变量、切换 `is_production=True`（保持 URL 不变）并修改在线接口 `X-Api-Token`，Worker 仍发出出站请求，靶机实际收到 `/v/MUTATED-VAR`、`X-Env: MUTATED-ENV-HDR`、`X-Api-Token: MUTATED_TOK`。 | 已彻底关闭并由 G2 全维度零出站 I/O 围栏测试验证 |
| **D2** | **P0** | `evidence_collector.py` 未按环境先分区即聚合必选绑定最新记录，也未拦截绑定删除/版本变化或无版本修订的静默沿用，导致不同环境部分通过可拼凑出整体通过，绑定删除后仍保留旧通过状态。 | 必选接口 1 在 `test` 通过、必选接口 2 在 `preprod` 通过，跨环境拼凑出 `mixed_env_derived_status="passed"`；随后删除两条执行绑定，仍返回 `after_link_delete_derived_status="passed"`。 | 已彻底关闭并由 G3 分环境裁决与绑定/版本变更测试验证 |
| **D3** | **P1** | `amend_manual_result` 原地更新 `TestRun` 状态与 `TestResult` 版本，但既不发布新的不可变 `Report` 修订，也不固化各修订快照，导致 `reports` 表仍停留在旧 `failed` 摘要，而 `get_report_detail` 实时重查数据库动态篡改历史报告读取结果。 | 手工修订后 `report_count_after_amend=1`、`stored_report_summary_status="failed"`，与 `run_status_after_amend="passed"` 矛盾；重读旧报告详情时返回已变更的 `passed`（`original_report_mutated_on_read=true`）。 | 已彻底关闭并由 G4 不可变修订与历史公开分享测试验证 |
| **D4** | **P1 / Gate** | 自动执行接口允许省略 `preview_digest` 直接入队；并发幂等仅依赖先查后插；Worker 租约回收缺少 `claim_token` 所有权围栏与非幂等操作落盘状态机，迟到 Worker 可能重复派发或覆盖提交。 | 不携带 `preview_digest` 直接调用 `POST /api/v1/projects/{pid}/case-runs` 返回 `201` 并实际发出 1 次出站 HTTP 请求。 | 已彻底关闭并由 G5 强制确认、并发幂等与崩溃恢复围栏测试验证 |

## 2. 复现阶段额外识别的隐蔽风险面

1. **`httpx` / `httpcore` 结构化对象日志泄漏**：`httpx` 通过 `record.args` 传递 `httpx.URL` / `httpx.Request` 实例，单纯正则过滤 `record.msg` 无法覆盖。已在 `backend/app/core/logging.py` 的 `RequestIdFilter` 中统一挂载至 `root`、`uvicorn.access`、`httpx`、`httpcore`，对 `msg` 与 `args` 中的 URL/Request/字符串执行递归脱敏。
2. **`AssetSummary.title` 路径明文回显**：`execution_link_service.py` 的 `_api()` 原本以 `f"{r.method} {r.path}"` 构造标题，导致接口 URL 内嵌 userinfo 或敏感查询参数直接进入预览响应、执行绑定列表、运行摘要与报告。已改用 `redact_url(r.path)` 统一清洗，并通过金丝雀测试验证预览、抽屉与报告全链路零泄漏。
