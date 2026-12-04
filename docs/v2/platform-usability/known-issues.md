# 已知问题、限制与待办跟踪（U0–U7）

本清单如实记录本地验收阶段已发现但超出本次范围或依赖外部环境的限制项，不隐藏、不弱化断言。

---

## 1. 环境依赖与未测项（非代码缺陷）

| 编号 | 类别 | 描述 | 当前状态 | 建议处理方式 |
| --- | --- | --- | --- | --- |
| **KI-01** | 跨浏览器覆盖 | 本机 Playwright 缓存仅包含 Chromium（`chromium-1255`），未安装 Firefox 与 WebKit 二进制。 | `NOT TESTED` | 服务器/CI 验收机安装 `npx playwright install firefox webkit` 后执行 `platform-usability.spec.ts`。 |
| **KI-02** | 外部服务真实联调 | 本地测试未连接真实远端 Codeup 仓库、真实飞书 Webhook、真实外部 LLM/Embedding 供应商与生产数据库。 | `PENDING SERVER ACCEPTANCE` | 按 [server-acceptance.md](./server-acceptance.md) 在隔离测试环境完成真实连通性与质量验收。 |
| **KI-03** | 历史 E2E 用例漂移 | `frontend/e2e/v2-full-regression.spec.ts` 第 80 行依赖旧版 AI 问答界面文案 `快速直接问答 (direct)`（由更早分支的重构改动，本次 U0–U7 未修改 AI 对话页）；其前 78 行（用例、需求、新可视化接口调试、场景远端选择器、数据工厂）均已实测通过。 | `KNOWN PRE-EXISTING` | 由 AI 对话/SuperAgent 迭代专项同步更新该既有 E2E 第 80 行断言。 |

---

## 2. 有意保留的架构与安全边界

| 编号 | 模块 | 说明 |
| --- | --- | --- |
| **KI-04** | 接口调试工作台 | 后端 `POST /apis/{api_id}/debug` 支持实时覆盖 `headers`/`query`/`body`/`body_type`，但请求 `method`/`path`/`auth_config` 从持久化接口定义读取。前端通过将主按钮动态切换为「保存并发送」无缝衔接，避免阻塞调试或静默发送旧值。 |
| **KI-05** | 测试用例导入安全 | 原生双表 XLSX 导入严格不恢复 `review_status`（固定重置为 `draft`），也不恢复原数据库主键或创建人，防止越权绕过审核流；CSV/XMind 导出属展示交换格式，完整无损往返请使用原生双表 XLSX。 |
| **KI-06** | 独立审计日志下线 | `/admin/audit-logs` 前端入口与 `GET /api/v1/audit-logs` 已移除，但后端 `audit_logs` 表及 `record_audit` 写入逻辑全部保留，运维审计需通过受控后端/数据库只读通道查询。 |
| **KI-07** | 前端打包块体积提示 | `vite build` 正常产出生产包（`1.21s`），其中第三方依赖块 `vendor-echarts` 约 `533 kB`（gzip `180 kB`），触发 Vite 500 kB 常规提醒，属既有图表库基线体量，不影响功能。 |
