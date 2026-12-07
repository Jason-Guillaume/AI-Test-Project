# AI-Test V2 执行可信度与资产追溯优化发布裁决（Release Decision）

- **评估对象**：分支 `rebuild/v2`（C0–C7 完整交付序列，基于 `7dcb9d461e3e662af0a7a4daf73d709fa8b714cd`）
- **裁决结论**：**`LOCAL READY / SERVER ACCEPTANCE PENDING`**
- **是否允许自动合入 `main` 或自动部署**：**否**（严格遵守仓库分支隔离与人工签核发布规则）

---

## 1. 裁决依据

| 门禁维度 | 要求标准 | 实测结果 | 状态 |
|---|---|---|---|
| **静态治理与架构契约** | Ruff（`C901 <= 15`）、Import Linter、前后端零循环依赖、命名/行数/函数长度、禁用依赖与许可证、OpenAPI 契约、前端 TS/ESLint/单测 | 8/8 全部通过；前端 `npm run build` 1.01s 零报错 | `PASS` |
| **全量后端回归测试** | 全仓库 pytest 零失败（含 C0–C6 新增 21 项专项验收测试及 B0–B9 / SuperAgent / RAG / 安全基线） | **`162 passed, 0 failed`**（耗时 `574.26s`） | `PASS` |
| **PostgreSQL 迁移矩阵** | 单一 head、空库初始化、B0 Head 含 6 张核心表 SHA-256 零损耗升级、`downgrade -1` 往返、Pre-B0 历史库跨越升级 | 4/4 迁移路径全部通过，6 张核心表前后 SHA-256 100% 匹配 | `PASS` |
| **并发与数据一致性实测** | 真实 PostgreSQL 多线程 `threading.Barrier` 并发完结与并发导入 CI 结果 | 6 路并发完结仅生成 1 份活跃报告、4 路并发上传仅落 1 条台账与 1 次运行，零 500 | `PASS` |
| **真实浏览器端到端验收（Chromium）** | 生产构建 `dist` + 隔离后端/库；1440px 亮色 & 1024px 深色；真实上传；0 console error / 0 page error / 0 HTTP 5xx | 9 个核心场景全部通过并采集 9 张实景截图；1024px 零横向溢出 | `PASS` |
| **浏览器跨引擎（Firefox / WebKit）** | Firefox & WebKit 复验 | 本机未安装对应二进制，已记录至 `server-acceptance.md` (SA-05) | `NOT TESTED` |
| **目标服务器外部集成验收** | 真实生产快照升级、真实 Codeup/飞书/LLM 凭据、真实多容器 RQ 拓扑 | 未触碰外部生产/测试服务，已完整拆列至 `server-acceptance.md` (SA-01~SA-07) | `NOT TESTED` |

---

## 2. 优先级排序的剩余待办与已知非阻塞项

| 优先级 | 项目 | 说明与处置建议 |
|---|---|---|
| **P1（合入前服务端必验）** | 执行 `server-acceptance.md` 中 SA-01 ~ SA-07 | 在目标测试/预发服务器克隆库上完成唯一键前置排查、升级演练、真实 Codeup 多流水线与飞书通知联调，以及 Firefox/WebKit 兼容性复验 |
| **P2（运维优化）** | 存量遗留 `pipeline:<id>` 资产归并 | 升级上线后按项目调用 `POST /automation-tests/reconcile-legacy?dry_run=true` 审核提案并确认执行 `dry_run=false` |
| **P3（体验打磨，非阻塞）** | 前端 chunk 体积提示 | `vendor-echarts` 构建产物 533 kB（gzip 180 kB）触发 Vite 500 kB 提示，属 ECharts 全量按需前既有体量，可在后续性能优化迭代中拆包 |
| **P3（测试告警清理，非阻塞）** | pytest 4 条非阻塞 Warning | 3 条来自测试文件导入 ORM 模型 `TestRun`/`TestResult` 触发 `PytestCollectionWarning`、1 条来自 Starlette `BlockingPortal` 弃用提示，均不影响运行与功能 |

---

## 3. 交付物完整性核对（`docs/v2/execution-integrity/`）
- [x] `baseline-findings.md`
- [x] `implementation.md`
- [x] `evidence-contract.md`
- [x] `identity-reconciliation.md`
- [x] `migration-and-rollback.md`
- [x] `test-results.md`
- [x] `server-acceptance.md`
- [x] `release-decision.md`
- [x] `screenshots/`（9 张实景 PNG 截图）
