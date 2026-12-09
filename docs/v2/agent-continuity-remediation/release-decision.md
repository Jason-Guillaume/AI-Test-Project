# 发布决策（Release Decision）

## 当前判定结论

**`LOCAL READY / SERVER ACCEPTANCE PENDING`**

## 判定依据

1. **所有本地强制门禁与 F0～F6 阻塞整改项均已实测通过**：
   - **F0**：`add_web_assets_and_bindings`（27 字符 `<= 32`）已在真实 PostgreSQL `VARCHAR(32)` 版本表通过历史库升级、降级、再升级与空库初始化验证，并已固化到 `quality_gate.py` 永久门禁。
   - **F1**：Agent 断线游标重连（`GET turns/{cid}/events/stream`、`after_id` / `Last-Event-ID`、`cursor.expired` / `turn.snapshot`）、事件去重、刷新/切回自动恢复与历史会话 Tool/Skill/MCP/委派轨迹已完整接入主工作台与业务页侧栏。
   - **F2**：Context Scope Preview、Manifest 分页明细、Task Partitions 覆盖率进度与「仅重试失败分片（保留已成功产物）」已完整接入前端，300 接口 + 2,000 用例规模（受控模型桩）验证通过。
   - **F3**：Web UI 自动化持久化资产库（创建/编辑/乐观锁/复制/归档恢复/页面对象定位器/业务用例关联/运行环境与数据模板执行/截图与 Trace 产物历史）已完整落地，替代原本地临时 `stepsJson` 状态。
   - **F4**：数据工厂资产关联、安全测试复测、流水线执行历史服务端分页、通知投递筛选、Allure 版本分页、接口批量关联与导入摘要校验加固、Supervisor 团队工具授权交集配置与实时预览 8 项入口全部补齐。
   - **F5**：Chromium 真实浏览器 15 项全旅程实测全部通过并留存 7 张截图（`screenshots/01~07`），0 运行时错误。
   - **F6**：10 项工程质量门禁（含 Ruff、Import Linter、循环依赖、行数与 Alembic 长度门禁、OpenAPI 契约、前端 TS/ESLint/单测/生产构建、Alembic 升降级与后端 238 项全量 pytest）全部通过。

2. **尚未验证的外部环境能力（需在服务器验收阶段完成，不标为已通过）**：
   - 真实外部 LLM 供应商按预算的线上流式回复、断线重连与模型降级验收（本轮大规模分片与端到端浏览器验收采用受控模型测试桩）；
   - 目标服务器多进程部署下的容器异常重启与跨进程实时事件流实测；
   - 真实外部飞书 Webhook 通知投递；
   - Firefox 与 WebKit 浏览器兼容性回归（本地 Playwright 1.64 期望 `firefox-1555`，而本地离线缓存为 `firefox-1572` / `webkit-2388`，需在目标验收机补装对应二进制后执行）。
