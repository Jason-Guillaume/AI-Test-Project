# SuperAgent 产品可用性与执行闭环 — 最终交付说明

## 1. 发布门禁结论

**当前状态：`LOCAL READY / EXTERNAL VALIDATION PENDING`**

- **为什么不是 `HOLD`**：本轮要求的全部本地工程与功能闭环（F0–F5 后端安全与持久化改造、01–03 & 07–08 前端三入口对话化与领域草稿编辑器、Alembic 迁移、OpenAPI 同步、真实 Docker OCI 容器边界隔离、Playwright 端到端多视口/双主题验收以及 10/10 全量本地质量门禁含 93 项后端回归）均已**100% 实测通过**，且定时 CI / Git / Allure / 飞书回归零退化。
- **为什么保留 `EXTERNAL VALIDATION PENDING`**：本机开发环境未配置外部真实 LLM 供应商 API 凭据与外部真实 MCP Server，受控模型测试不可替代真实外部服务验收。项目负责人请在授权服务器完成下方第 3 节的外部验收后，再决定是否解除生产放行门禁。

## 2. 交付产物清单

- **独立特性分支**：`feature/v2-superagent-usability-closure`（起点 `rebuild/v2 @ 94d3a76`，未强推、未越权合并 `main` 或 `rebuild/v2`）。
- **数据库迁移**：`backend/alembic/versions/add_superagent_usability_and_closure_tables.py`（单一 head `add_superagent_closure`，新增 5 张闭环表，总物理表 91 张且与 ORM 100% 一致，已通过空库初始化与 `upgrade -> downgrade -> upgrade` 校验）。
- **核心文档与视觉证据**：
  - 实施进度：[progress.md](progress.md)
  - 验收报告与迁移矩阵：[acceptance.md](acceptance.md)
  - 开源复用台账：[source-reuse.md](source-reuse.md)
  - 已知问题与待验项：[known-issues.md](known-issues.md)
  - 目标设计参考图：`docs/v2/superagent/ux-reference/{01-chat-home.png,02-collaboration.png,03-context-assistant.png}`
  - 实机验收截图：`docs/v2/superagent/agent-usability/screenshots/*.png`（6 张）

## 3. 授权服务器剩余外部验收清单（供项目负责人执行）

1. **数据库升级**：在独立预发/验收库执行 `cd backend && alembic upgrade head`，确认表结构平滑升级至 `add_superagent_closure`。
2. **多模型真实联调**：在「系统管理后台 → 模型中心」配置并启用至少两个不同供应商的真实模型（快模型标记 `fast_chat`，强模型标记 `reasoning,coding`）：
   - 进入「AI 对话（`/workspace/ai/new`）」无须任何设置直接提问，验证流式首字输出、多轮追问与 `我的任务` 无杂项；
   - 发起需多步拆解的测试任务，观察右侧工作区自动展开、多 Worker 并行、审核草稿与真实供应商 `usage_source="provider"` 用量/成本核销。
3. **真实 MCP 审批续跑**：在目标项目登记启用一台受控外部 MCP Server，配置至少 1 个 `requires_approval: true` 工具，验证挂起审批 → 批准/拒绝 → 沿同一历史续跑及重复审批 409 拦截。
4. **生产主机 OCI 沙箱配置**：在目标机配置：
   ```bash
   SCRIPT_ISOLATION_BACKEND=oci
   SCRIPT_OCI_RUNTIME=docker
   SCRIPT_OCI_ALLOWED_IMAGES="<registry>/<image>@sha256:<64位摘要>"
   SCRIPT_OCI_DEFAULT_IMAGE="<registry>/<image>@sha256:<64位摘要>"
   ```
   验证未配置时保持 `SCRIPT_SANDBOX_UNAVAILABLE`，配置后脚本运行在无特权只读断网容器中执行并按时清理。
