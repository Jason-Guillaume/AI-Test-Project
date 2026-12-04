# 测试服务器验收与上线前核查清单（Server Acceptance）

> 本清单用于运维/测试负责人在**独立的测试或预发服务器**执行最终验收。本地 `LOCAL READY` 不可替代以下服务器侧实测步骤。

---

## 1. 部署前检查（严禁触碰旧生产库）
1. 确认目标环境使用独立 PostgreSQL 16（含 `pgvector`）与独立 Redis 实例，切勿指向旧生产数据库。
2. 检查分支代码来自 `feature/platform-usability-completeness`（合入主干前先经评审）。
3. 本次 U0–U7 **未新增/修改 Alembic 迁移脚本**；若目标库落后于 `add_rag_ecosystem_cols`，正常执行：
   ```bash
   cd backend && alembic upgrade head
   ```
4. 确认 `ENVIRONMENT=production` 或 `staging`、`SECRET_KEY` 已设为强随机密钥，且 Allure 正向鉴权缓存保持关闭策略不变。
5. 重新构建并发布前端静态产物：
   ```bash
   cd frontend && npm ci && npm run build
   ```

---

## 2. 服务端冒烟与核心契约验收步骤

### 2.1 健康检查与审计下线验证（U1）
- [ ] `GET /healthz` 与 `GET /readyz` 均返回 `200 OK`。
- [ ] `GET /api/v1/audit-logs` 返回 `404 Not Found`。
- [ ] 登录管理后台：左侧无「审计日志」菜单；直接访问 `/admin/audit-logs` 自动跳转 `/admin/overview` 并显示下线提示；管理概览展示真实组织/项目/用户数与健康探针状态。
- [ ] 在数据库只读查询 `SELECT count(*) FROM audit_logs`，确认新业务写操作仍持续脱敏写入内部审计表。

### 2.2 统一导入导出与无损 XLSX 往返（U2）
- [ ] **接口导入导出**：在接口测试页拖拽真实 OpenAPI / Postman / cURL 文件，验证默认策略为「跳过冲突」、预览不落库、确认导入后正常入库；导出 OpenAPI JSON 检查不含 `Authorization`/`Cookie`/`X-Api-Key` 等敏感头。
- [ ] **用例无损往返**：在项目 A 创建含嵌套套件、多步操作/单步预期/数据引用及 `=SUM(A1:A2)` 文本的用例 -> 导出原生双表 XLSX -> 在 Excel/WPS 打开确认公式未执行 -> 在项目 B 导入确认步骤、目录与公式原文 100% 还原且审核态重置为 `draft`。
- [ ] **安全边界**：上传 `.xls`、损坏 `.xlsx` 或畸形 cURL 均返回明确中文 `400` 提示（无 `500`）。

### 2.3 大规模分页与模块闭环（U3 & U4）
- [ ] 在 >100 条用例/接口的真实项目中，验证翻页到末页、跨页勾选批量操作、回收站「已归档用例」页签精准显示归档项。
- [ ] 在业务场景页面使用远端接口选择器搜索第 100 条之后的接口，执行原地保存（版本号递增）、另存副本与删除。
- [ ] 缺陷管理：生成公开分享链接 -> 外部开发提交修复反馈 -> 内部审核「通过回写」并确认缺陷状态自动更新。

### 2.4 接口可视化工作台与流水线一站式凭据绑定（U5）
- [ ] 接口调试台使用表格视图添加 Query/Header、快捷插入 `{{变量}}`、切换 JSON 视图、测试「保存并发送」与脱敏复制 cURL。
- [ ] 本地流水线「登记远端仓库」弹窗中点击「新建凭据」并绑定真实受控 Git 仓库，验证代码拉取、Allure 报告生成与飞书通知投递正常。

### 2.5 跨浏览器与多角色验收（U6 & U7）
- [ ] 使用 `viewer` / `tester` / `admin` 三个真实账号分别验证 RBAC 权限拦截。
- [ ] 在 Chromium、Firefox、WebKit/Safari 与 `1024 / 1280 / 1440 / 1920` 视口及暗黑模式下抽查核心页面。
- [ ] 若环境接入了真实外部 LLM/Embedding 供应商，另行完成真实 RAG 检索与 Agent 任务质量验收。
