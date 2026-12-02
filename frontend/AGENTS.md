# 前端开发约定（AI-Test-Project V2）

- 在 `frontend` 目录使用 npm，按 `package-lock.json` 安装依赖（`npm ci`）。代码遵循领域分层组织：
  - `src/app/`：应用入口、设计 Token（`designTokens.ts`）、主题提供者（`ThemeProvider.tsx`）、路由表（`workspaceRoutes.tsx` / `adminRoutes.tsx`）。
  - `src/domains/<domain>/`：各业务域按 `api/`、`components/`、`hooks/`、`pages/` 组织，同域高内聚、严禁循环依赖。
  - `src/shared/`：跨领域共享能力，包括统一 Axios 客户端（`src/shared/api/httpClient.ts`）、OpenAPI 强类型映射（`src/shared/api/types.ts` & `src/api/schema.d.ts`）、认证与项目上下文（`src/shared/auth/`、`src/shared/project/`）、页面上下文（`src/shared/context/PageContext.tsx`）、共享布局与组件（`src/shared/layouts/`、`src/shared/components/`）及产物编辑器注册表（`src/shared/artifacts/`）。
- 业务请求统一复用 `src/shared/api/httpClient.ts`，SSE 流式读取使用带 Bearer Token 与 `Last-Event-ID` 的 fetch reader（禁止将 JWT 拼入 URL 查询参数）。改动后端接口后必须同步重新生成 `frontend/openapi.json` 与 `src/api/schema.d.ts`。
- 保持统一简体中文界面用语与设计系统 Token（50px 顶部栏、212px 左侧导航、400px 可折叠右侧 `SuperAgentPanel`），严禁硬编码脱离主题的色值，弹窗与抽屉统一使用 Ant Design 5 的 `destroyOnHidden`（禁止使用已废弃的 `destroyOnClose`）。
- 文件物理行数硬红线：页面文件 `*Page.tsx <= 300` 行，普通组件 `<= 250` 行，自定义 Hook `<= 200` 行，API/服务模块 `<= 300` 行；禁止在文件路径中使用阶段编号或临时命名（`phase`/`p0`..`p7`/`new`/`old`/`final`/`temp`/`refactor` 等）。
- 提交前必须执行 `npm run typecheck`、`npm run lint`（`--max-warnings=0`）、`npm test` 与 `npm run build`，并在仓库根目录通过 `python3 scripts/quality_gate.py`。
