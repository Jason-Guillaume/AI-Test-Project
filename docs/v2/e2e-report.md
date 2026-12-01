# AI-Test-Project V2 端到端回归测试报告

## 1. 测试环境

- **运行方式**：真实 Docker Compose V2 全栈（`docker-compose.v2.yml`）
  - PostgreSQL 16：`atp-v2-postgres`（`127.0.0.1:5433`，`testplatform_v2`，53 张物理表，`0003_p4_p5_ai (head)`）
  - Redis 7：`atp-v2-redis`（`127.0.0.1:6380`）
  - FastAPI Backend：`atp-v2-backend`（`http://127.0.0.1:8010`，健康状态 `healthy`）
  - Nginx Frontend：`atp-v2-frontend`（`http://127.0.0.1:5180`）
- **浏览器引擎**：Playwright Chromium 真实无头浏览器。

## 2. 执行命令与结果

```sh
cd frontend
E2E_BASE_URL=http://127.0.0.1:5180 npx playwright test e2e/p1-smoke.spec.ts e2e/v2-full-regression.spec.ts --reporter=list
```

**实测结果：`2 passed (11.1s)`（0 failed，0 flaky）**

| 测试套件 | 用例名称 | 覆盖链路 | 耗时 | 结果 |
| --- | --- | --- | --- | --- |
| [p1-smoke.spec.ts](file:///Users/a1/Desktop/ai-test-project/frontend/e2e/p1-smoke.spec.ts) | `V2 P1 基础浏览器 E2E：登录、创建组织、创建项目、查看审计并安全退出` | 未登录重定向 `/login` → 管理员登录 → 工作台统计 → 创建组织并落库验证 → 创建项目并落库验证 → 操作审计记录验证 → 安全退出 | 4.2s | **PASSED** |
| [v2-full-regression.spec.ts](file:///Users/a1/Desktop/ai-test-project/frontend/e2e/v2-full-regression.spec.ts) | `V2 P6-P7 全平台菜单与核心闭环真实浏览器 E2E 回归` | 登录 → 逐一访问并渲染验证全部 14 个 V2 核心路由（工作台/组织/项目/接口测试/测试管理/缺陷/报告/自动化/工具箱/Agent 工作台/AI 中心/AI 评测/操作审计/用户管理）→ 页面刷新认证态与数据一致性验证 → 安全退出 → 断言全流程 **0 未捕获前端 JS 异常**、**0 后端 HTTP 5xx 响应** | 6.0s | **PASSED** |

## 3. 后端全链路集成测试补充

配合后端 `pytest tests/ -v`（14 passed in 18.83s），已覆盖：
- 接口导入/契约测试/执行、测试用例/套件/计划/场景、缺陷与飞书匿名分享回写、报告导出、数据工厂、Mock、Playwright Web UI 自动化、Jenkins MCP SSE & Git Smart HTTP、安全扫描；
- Pydantic AI Agent SSE、工具审批、Skill、MCP、AI 用例生成闭环、混合检索 RAG、LLM/Agent/RAG/ASR/说话人/FunASR/AI 安全评测。
