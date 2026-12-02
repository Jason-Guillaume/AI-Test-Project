# 本地验收门禁测试记录与证据（L01–L09）

> **测试分支**：`feature/v2-scheduled-ci-allure-delivery`（基线 `3bb1899`）  
> **执行日期**：2026-12-02  
> **工具链版本**：Python `3.14.5` · pytest `9.1.1` · allure-pytest `2.16.2` · OpenJDK `17.0.20.1` · Allure CLI `2.46.2` · Node `24.21.0` · PostgreSQL 16（独立测试库 `127.0.0.1:5433/testplatform_v2_test`）· Redis 7（`127.0.0.1:6380/1`）  
> **发布判定**：后端与前端构建及 L01–L07、L09 全绿；L08 浏览器截图留证尚未在本轮运行；服务器端验收保持 **`SERVER ACCEPTANCE PENDING`**。

---

## 1. 门禁逐项结果总览

| 门禁 | 验证内容 | 状态 | 实测命令与关键证据 |
| --- | --- | --- | --- |
| **L01** | 真实双提交双分支本地裸 Git 仓库检出、固定历史 SHA、无效分支显式报错、禁止 URL 内嵌凭据、Runner 预检 | **PASS** | `tests/test_scheduled_ci_git_and_allure.py::test_l01_l02_l03_l05_l07_git_pytest_allure_and_security` |
| **L02** | 真实 `pytest` + `allure-pytest`（pass / assert fail / fixture error / skip / parametrize），保留原始退出码与原始结果 | **PASS** | 同上 + `tests/test_local_pipelines.py` |
| **L03** | 固定 Allure 2 CLI（`2.46.2`）多目录聚合生成完整静态包、双运行独立不可变 URL、旧报告仍可打开、完整 ZIP 归档 | **PASS** | 同上（验证 `index.html`、`widgets/summary.json`、`data/` 与完整 ZIP） |
| **L04** | 时区转换（`Asia/Shanghai` 09:00 → `01:00 UTC`，既有 `UTC` 保持不变）、Occurrence Key 原子去重、重叠跳过审计、服务身份无管理员兜底、指纹幂等与真实 Redis 分布式锁互斥 | **PASS** | `tests/test_scheduled_ci_scheduler_and_feishu.py::test_l04_timezone_occurrence_dedup_overlap_auth_and_redis_lock` |
| **L05** | 权威汇总口径匹配 Allure `widgets/summary.json`（分母不含 skipped，零有效用例 `N/A`，重试次数独立对账，双分片聚合 6 用例通过率 60.0%） | **PASS** | `test_l01_l02_l03_l05_l07_git_pytest_allure_and_security` + `test_l05_canonical_summary_zero_eligible_and_retries` |
| **L06** | 受控传输层捕获飞书交互式卡片载荷：HMAC-SHA256 验签、无密钥泄露、HTTP 200 业务码非 0 判失败、瞬态 503 重试恢复、超时判 `uncertain`、去重防重发与手动重发 | **PASS** | `tests/test_scheduled_ci_scheduler_and_feishu.py::test_l06_feishu_card_payload_business_codes_retry_and_resend` |
| **L07** | 限时分享令牌访问、安全响应头（`X-Content-Type-Options: nosniff`、`CSP`）、路径穿越拦截、跨项目 404 隔离、ZIP 完整性、留存清理保护有效分享、过期失效 | **PASS** | `test_l01_l02_l03_l05_l07_git_pytest_allure_and_security` |
| **L08** | Playwright 真实浏览器端到端交互与多视口截图留证（`docs/v2/ci-delivery/screenshots/`） | **PENDING** | 前端 `typecheck` / `eslint --max-warnings=0` / `vite build` 均已通过；待启动本地前后端完整栈后运行 Playwright 并补齐真实截图 |
| **L09** | 全量后端回归、前端类型检查/ESLint/单测/构建、Alembic 单头与升级/降级/空库初始化、Ruff/Import Linter/循环依赖/行数/函数长度 | **PASS** | `python3 scripts/quality_gate.py`（10/10 全通过；后端 **83 passed, 0 failed, 0 skipped**，耗时 252.13s） |

---

## 2. 实际执行命令与汇总输出

1. **定向本地验收套件（L01–L07）**：
   ```bash
   cd backend && .venv/bin/pytest tests/test_scheduled_ci_git_and_allure.py tests/test_scheduled_ci_scheduler_and_feishu.py -v
   # 结果：4 passed, 1 warning in 37.38s
   ```
2. **前端类型检查、静态检查与生产构建**：
   ```bash
   cd frontend && npm run typecheck && npm run lint && npm run build
   # 结果：tsc -b --noEmit 通过；eslint --max-warnings=0 通过；vite build 861ms 构建成功
   ```
3. **全仓库本地自动化质量门禁（L09）**：
   ```bash
   python3 scripts/quality_gate.py
   # 结果：
   # [PASS] 1. Ruff 静态检查与复杂度（C901 <= 15）
   # [PASS] 2. Import Linter 架构边界（3 kept, 0 broken）
   # [PASS] 3. 前后端循环依赖检查（后端 15 模块，前端 135 节点）
   # [PASS] 4. 命名、行数、函数长度（<= 80 行）与豁免校验
   # [PASS] 5. 语法与失效导入检查
   # [PASS] 6. 禁止依赖与许可证台账
   # [PASS] 7. 前后端 OpenAPI 契约一致性
   # [PASS] 8. 前端 TS/ESLint/单测
   # [PASS] 9. Alembic 升降级与空库初始化（add_scheduled_ci_delivery）
   # [PASS] 10. 后端 pytest 全量回归（83 passed, 1 warning in 252.13s）
   ```

---

## 3. 如实记录的缺口与边界

1. **L08 真实浏览器 Playwright 截图留证**：本轮已完成前端全量编译、类型与 ESLint 零告警验证及后端 API 端到端闭环，但尚未起本地全栈运行 Playwright 生成 `docs/v2/ci-delivery/screenshots/` 浏览器截图，因此诚实标记 L08 为 **PENDING**。
2. **服务器端验收（S01–S07）**：真实服务器域名 TLS、私网/公网 Codeup 仓库凭据、办公网访问 Allure 链接与真实飞书群收件回执需由项目负责人在部署后按 `server-acceptance.md` 执行并签字，当前保持 **`SERVER ACCEPTANCE PENDING`**。
3. **SuperAgent 遗留项（F0–F6）**：按 CI-0 要求冻结延期，既有 `HOLD` 结论保持不变。
