# 前端开发约定（V2 React 18 + TypeScript Strict + Ant Design 5）

1. **目录与模块结构**：
   - `frontend/src/api/`：HTTP 客户端（`client.ts`）、基础底座接口（`endpoints.ts`）、测试域接口（`testing.ts`）、AI 与知识库接口（`aiWorkspace.ts`）以及 OpenAPI 自动生成类型（`schema.d.ts`）。禁止以开发阶段命名文件。
   - `frontend/src/auth/`：认证上下文、登录态守卫与管理员守卫（`RequireAuth` / `RequireAdmin`）。
   - `frontend/src/layouts/` 与 `frontend/src/components/`：统一布局（`AppLayout`）与跨页面公共组件（`PageShell`、`ProjectSelector`、`StatusView`）。
   - `frontend/src/pages/<Domain>/`：各业务域页面入口 `index.tsx`（<= 300 行）及其拆分后的独立子组件（<= 250 行）。
2. **数据请求与状态管理**：
   - 统一通过 `src/api/client.ts`（baseURL 为 `/api/v1`）发起请求，使用 TanStack React Query 管理服务端状态，写入成功后精准失效对应 `queryKey`。
   - 保持全中文 UI 文案与错误提示，使用 `App.useApp()` 的 `message` / `modal`，禁止使用静态 `message.xxx`。
3. **代码规模与命名**：
   - 页面入口 <= 300 行，组件 <= 250 行，函数 <= 80 行；采用 TypeScript strict，避免隐式 `any`。
4. **本地检查**：
   - 在 `frontend/` 运行 `npm run typecheck`、`npm run lint`、`npm test`、`npm run build`，或从仓库根目录统一执行 `python3 scripts/quality_gate.py`。
