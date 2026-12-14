# Knowledge Center 发布判定报告（Release Decision）

> **最终判定**：**`LOCAL READY / SERVER ACCEPTANCE PENDING`**  
> **特性分支**：`feature/knowledge-center`（基于 `feature/runtime-reliability @ dbaf70d5765d2bc0ce741c7c7257f9f7cf13302f`）  
> **自动合入 `main` / 生产部署**：**否**（严格遵守未经授权不合入主干、不部署生产红线）

## 1. 门禁汇总

| 门禁类别 | 状态 | 说明 |
|---|---|---|
| 代码静态检查与复杂度（Ruff / C901 <= 15） | **PASS** | 0 错误 |
| 架构依赖边界（Import Linter & 循环依赖） | **PASS** | `3 kept, 0 broken`，严守 `knowledge` 零反向导入 `agents` |
| 命名规范、物理行数、函数长度与豁免表 | **PASS** | 全部新增与修改文件严格在门禁上限内 |
| OpenAPI 实时契约与 TS 生成类型一致性 | **PASS** | `frontend/openapi.json` 与 `frontend/src/api/schema.d.ts` 100% 同步 |
| 前端 TypeScript / ESLint / 单测 / 生产构建 | **PASS** | 0 errors，0 warnings |
| Alembic 迁移单头、升降级与存量表兼容性 | **PASS** | 单头 `add_knowledge_center_tables`（27 字符），物理表 103 张与 ORM 100% 一致 |
| 后端全量 pytest 回归（321 用例，含 26 个 KC 专属测试） | **PASS** | 全部通过，存量 RAG/SuperAgent/Runtime-Reliability 零回归 |
| 305 文档 / 2,141 章节本地性能基准 | **PASS** | 核心读取端点 warm p95 `14~34 ms`（远优于 `500 ms / 1 s` 目标），0 被动 LLM 调用 |
| Playwright Chromium 全栈浏览器验收（AC19 / AC20） | **PASS** | `1 passed`，`pageErrors=0`，`consoleErrors=0`，5 张脱敏截图落盘 |
| Firefox / WebKit 跨浏览器矩阵 | **NOT RUN** | 本地未安装对应版本二进制，列入服务端验收补充清单 |
| 目标服务器实测（SA-01~SA-25，真实 LLM/跨进程 RQ/并发压测） | **NOT RUN** | 需独立授权窗口与受控预算后按 `server-acceptance.md` 执行 |

## 2. 已知非阻塞观察项

1. **全站共享顶栏在 390px 窄屏下的横向宽度**：`KnowledgeBasePage` 及知识中心 `.atp-page-shell` 容器在 390×844 下零横向溢出，但平台共享 `PlatformLayout` 顶栏在 390px 下存在 `scrollWidth=536 > 390`（属于全站布局范围，不阻塞本特性本地就绪，可在后续全站移动端专项中统一优化）。
2. **跨浏览器与真实模型验收**：Firefox/WebKit 浏览器验证与真实授权 Chat 模型生成质量/计费压测在独立授权的目标验收环境中补齐后，方可升级为 `SERVER VERIFIED / RELEASE CANDIDATE`。

## 3. 放行前下一步

1. 由维护者审阅 `feature/knowledge-center` 相对 `feature/runtime-reliability` 的变更并决定合并顺序。
2. 按 `docs/v2/knowledge-center/migration-and-rollback.md` 在隔离预发环境完成备份与迁移演练（默认关闭 `auto_summarize`）。
3. 按 `docs/v2/knowledge-center/server-acceptance.md` 完成 SA-01~SA-25 独立授权实测后，再进入生产发布审批。
