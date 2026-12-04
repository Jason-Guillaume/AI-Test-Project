# 发布门禁判定报告（Release Decision）

## 最终判定状态

> **`LOCAL READY / SERVER ACCEPTANCE PENDING`**

- **判定日期**：2026-12-04
- **目标分支**：`feature/platform-usability-completeness`（基于 `702551f98e3722e78aea4f1142ce28f0167d9db2`）
- **合入与部署状态**：尚未合入 `main`，未执行推送或线上容器变更。

---

## 1. 本地门禁达成核查

| 门禁维度 | 判定 | 依据 |
| --- | --- | --- |
| **U0 基线与缺口矩阵** | **PASS** | [capability-gap-matrix.md](./capability-gap-matrix.md) 与 5 张改造前截图已冻结归档 |
| **U1 独立审计 UI 下线与内部留存** | **PASS** | `/api/v1/audit-logs` 404、前端入口彻底移除、重定向生效、内部 `audit_logs` 持续脱敏记录 |
| **U2 统一导入导出与无损 XLSX** | **PASS** | 4 步向导、默认 `skip`、防漂移 409、原生双表 XLSX 实浏览器下载+跨项目无损往返、零 `<f>` 公式标签 |
| **U3 大规模分页与嵌套树** | **PASS** | >120 条接口/用例末页可达、恒定 5 SQL、回收站 `archived_only` 修复、`RemoteResourceSelect` 落地 |
| **U4 核心与工具模块生命周期闭环** | **PASS** | 场景原地保存与 409 乐观锁、用例冲突恢复、需求/缺陷审核回写、Mock/安全/数据工厂/Web/脚本/计划全闭环 |
| **U5 & U6 工作台、一站式凭据与交互规范** | **PASS** | 接口可视化 Key-Value/Auth/Body 与脱敏 cURL、流水线仓库弹窗一站式新建绑定加密凭据、无障碍与双主题通过 |
| **U7 本地自动化验证与文档交付** | **PASS** | 10 项工程门禁、123 项后端测试（含 7 项新增契约测试）、5/5 Chromium E2E、`npm run build`（1.21s）及 10 份交付文档全部齐备 |

---

## 2. 为什么尚未标注 `RELEASE READY`（升级为 `RELEASE READY` 的前置条件）

本报告严格区分**本地隔离验收**与**真实服务器验收**，以下项需在独立测试服务器完成后方可签发 `RELEASE READY`：

1. 按 [server-acceptance.md](./server-acceptance.md) 在独立测试服务器完成真实代码部署、真实 Git 仓库拉取、真实飞书通知与多角色账号冒烟。
2. 补充运行 **Firefox** 与 **WebKit/Safari** 实浏览器兼容验收（本地仅预装 Chromium）。
3. 若本次上线同步依赖外部真实 LLM/Embedding 供应商的 RAG 检索效果，需在目标环境单独执行真实供应商质量验收（本地受控桩测试不可替代真实供应商质量判定）。
