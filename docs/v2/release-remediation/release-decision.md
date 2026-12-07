# 发布阻断项修复验收决策（Release Decision）

## 1. 最终结论

**`LOCAL READY / SERVER ACCEPTANCE PENDING`**

- **基线提交**：`rebuild/v2 @ 43595952b0f122debd03ec6c46be2245b717d7e3`
- **工作分支**：`fix/release-blocker-remediation`
- **已验证代码候选 SHA**：`138ea51be1816addde3ff9564b1b0a5a306d9261`（本决策文档与证据包作为紧随其后的文档提交附着于同一分支）
- **决策依据**：所有本地强制门禁（G1–G7，含 `scripts/quality_gate.py` 10/10、173/173 全量 `pytest`、带历史数据 SHA-256 迁移矩阵、生产构建与 Chromium 真实浏览器 7 项回归）全部通过；因未执行且按约束禁止自动执行远程服务器部署、真实 Redis/多进程 RQ Worker 验收、外部密钥管理配置与 Firefox/WebKit 跨浏览器测试，当前状态严格定性为 **本地就绪、待服务器验收签字**，禁止跳过服务器验收直接合并 `main` 或上线。

## 2. 本地强制门禁汇总表（G1–G7）

| 门禁 | 对应缺陷域 | 状态 | 关键证据 |
|---|---|---|---|
| **G1** | D0（执行快照加密、密钥轮换、全链路脱敏与日志净化） | **PASS** | `test_execution_secret_isolation.py` 3/3 PASS；14 个公开/持久化/日志面零金丝雀泄漏；干跑盘点接口零回显明文；Chromium DOM 零泄露。 |
| **G2** | D1（规范配置指纹与全维度运行前围栏、双模式重跑守卫） | **PASS** | `test_execution_config_fencing.py` 2/2 PASS；环境头/变量/生产标记/凭据/嵌套场景步骤变更均零出站 I/O 阻断。 |
| **G3** | D2（分环境证据分区、版本化历史与显式复核） | **PASS** | `test_evidence_history_isolation.py` 3/3 PASS；`test_evidence_verdicts.py` PASS；跨环境不拼凑通过、未知环境不背书命名环境、列表/详情/需求覆盖率一致。 |
| **G4** | D3（手工修订不可变报告版本、原分享链接只读、发布失败恢复） | **PASS** | `test_report_revisions_and_recovery.py` PASS；Chromium 验证 `v1 历史修订` / `v2 当前` 与匿名公开分享 `v1` 不可变快照。 |
| **G5** | D4（强制预览确认、原子幂等与 Worker 所有权围栏） | **PASS** | `test_report_revisions_and_recovery.py` 2/2 PASS；缺省 `preview_digest` 返回 422、并发幂等单发、篡改返回 409、失活 Worker 阻断与非幂等 `ambiguous_unknown` 对账保护。 |
| **G6** | 迁移、回滚与本地全仓门禁 | **PASS** | `scripts/quality_gate.py` 10/10 PASS；带数据升级 9 张表 SHA-256 100% 一致；单修订零损回滚、多修订防误降级唯一守卫验证通过；前端生产构建 PASS；Chromium 7/7 PASS（0 控制台错误 / 0 页面异常 / 0 5xx）。 |
| **G7** | 既有功能无回归与范围红线 | **PASS** | 后端全量 `173 passed, 0 failed`（含 Allure/JUnit、Git/CI、稳定自动化身份、SuperAgent/RAG、安全与认证）；零 `langgraph`/`jiwer`/`funasr`/外部 CI；未恢复已下线模块。 |

## 3. 未测与待服务器验收项（明确交接）

以下项不属于本地代码阻断，但在正式发布前必须完成（详操作步骤见 [`server-handoff.md`](server-handoff.md)）：

1. 服务器安全配置中心注入 `ENCRYPTION_KEY` / `ENCRYPTION_KEY_ID` 并完成密钥轮换演练；
2. 真实服务器数据库备份、`alembic upgrade head` 与管理员执行 `legacy-manifest-inventory` 干跑盘点及审批后清理；
3. 真实 Redis + 独立多进程 RQ Worker、Nginx/集中日志系统脱敏抽检；
4. Firefox 与 WebKit 跨浏览器回归（本地 `NOT TESTED`，原因：本地 Playwright 缓存未安装对应浏览器二进制）。

## 4. 证据包索引

- [`findings.md`](findings.md) — 基线 `4359595` 源码核验与实证复现对照
- [`implementation.md`](implementation.md) — D0–D4 修复架构、数据契约与前后端实现说明
- [`test-results.md`](test-results.md) — G1–G7 全量门禁、单测、构建与浏览器回归实测记录
- [`migration-and-rollback.md`](migration-and-rollback.md) — 单次可逆迁移、带数据 SHA-256 校验与回滚风险约束
- [`server-handoff.md`](server-handoff.md) — 服务器端密钥、历史清单盘点清理与跨浏览器验收清单
- `screenshots/` — 5 张 Chromium 端到端脱敏截图
