# 00 - 旧项目全量审计与功能处置矩阵

> 基准分支：`origin/main` | 基准 Commit SHA：`f1cc22d3cc8191d736f6953553c258ca3fa989bc`（`f1cc22d`）
> 所有结论均基于实际代码扫描（`backend/app`、`backend/alembic`、`backend/tests`、`frontend/src`、`frontend/e2e`、`docs`、Docker/脚本）与只读数据库核验，不以历史交付报告作为可用依据。

## 1. 量化盘点基线

| 维度 | 旧系统实测值 | 核验方式 |
| --- | ---: | --- |
| 后端 Python 文件 / 代码行 | 792 文件 / 115,811 行 | `find backend/app -name '*.py'` |
| 前端 TS/TSX 文件 / 代码行 | 294 文件 / 61,244 行 | `find frontend/src` |
| ORM `__tablename__` 定义 / 真实库表 | 302 处 / 210 张（`testplatform_dev`） | `grep '__tablename__'` / `information_schema.tables` |
| Alembic 历史迁移脚本 | 114 个 | `ls backend/alembic/versions/*.py` |
| 后端 pytest / 前端 Playwright E2E | 111 个 `.py` / 12 个 `.spec.ts` | `ls backend/tests` / `ls frontend/e2e` |
| 顶层平铺目录 | 12 个（`agents`/`core`/`execution`/`features`/`knowledge`/`lifecycle`/`llm`/`mcp`/`orchestration`/`platform`/`skills`/`tools`） | `ls backend/app` |

---

## 2. 旧系统功能 9 维度审计与分类矩阵

处置分类定义：**必须迁移** / **成熟组件替换** / **重新设计** / **合并** / **废弃** / **暂缓** / **待真实验证**。

| 模块 / 功能域 | 前端页 | 后端 API（路由数） | 真实业务 | DB 持久化（ORM 表） | 可执行测试 | 无效入口 / 重复问题 | 必须保留 | 开源替代 | 最终分类 | 落地阶段 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 用户认证、组织、项目、环境 | 有 | 有（`platform/`） | 是 | 是（16） | 有 | 权限与 `core/` 混杂 | 是 | TestJam + FastAPI Template | **成熟组件替换** | **P1（已完成）** |
| 测试管理（套件/用例/计划/执行/结果） | 有 | 有（89） | 是 | 是（45） | 有（3 文件） | 45 表过度拆分；与 `business`/`execution` 重叠 | 是 | `jamofer/testjam` (MIT) | **成熟组件替换** | P2 |
| 业务场景管理（`business`） | 有 | 有（47） | 部分 | 是（23） | 有（18 文件） | 与接口编排、测试套件高度重叠，维护成本极高 | 部分（编排能力） | 并入 `api_testing` / `test_management` | **合并** | P2–P3 |
| 缺陷管理 + 飞书分享 + 状态回写 | 有 | 有（52） | 是 | 是（20） | 有（7 文件 + E2E） | 20 张表过重，但飞书公开分享与状态回写为特色需求 | 是 | TestJam `bugs` + 最小化飞书扩展 | **成熟组件替换** | P2 |
| 接口目录（OpenAPI/Excel/curl 导入） | 有 | 有（25） | 是 | 是（18） | 有（3 文件 + E2E） | 执行器与测试管理割裂 | 是 | 参考 Bruno Schema + Schemathesis + httpx | **重新设计** | P2–P3 |
| 报告与公开报告 | 有 | 有（5） | 是 | 是（2） | 有（3 文件） | 报告与各执行模块分散 | 是 | TestJam `public_reports` + Allure | **成熟组件替换** | P2–P3 |
| 测试数据中心（Data Factory） | 有 | 有（44） | 是 | 是（23） | 有（9 文件） | 23 表过重，存在过度封装 | 是 | GeniusQA tools + Faker | **成熟组件替换** | P3 |
| HTTP Mock 管理 | 有 | 有（28） | 部分 | 是（8） | 0 独立文件 | 自研 HTTP Mock 代理维护高 | 是 | WireMock 独立服务 | **成熟组件替换** | P3 |
| Web UI 自动化 | 有 | 有（27） | 部分 | 是（5） | 0 独立文件 | `WebUI` 与 `WebUIAgent` 双页面割裂 | 是 | Playwright Python + Playwright MCP | **合并** | P3–P4 |
| 安全测试（ZAP） | 有 | 有（51） | 部分 | 是（25） | 0 独立文件 | 110 文件/18,389 行/25 表严重膨胀 | 是 | OWASP ZAP 容器集成 + 统一结果协议 | **重新设计** | P3 |
| 自动化中心（Dagu/Jenkins/云效/Git） | 有 | 有（33） | 是 | 是（11） | 有（3 文件） | 需保留 Jenkins MCP SSE/数组兼容与纯 HTTP Git 分支 | 是 | 外部流水线集成 + 统一 `jobs` 表 | **必须迁移** | P3 |
| Agent 编排 / 运行时 / 治理 / 工具 / Skill / MCP | 有（多页） | 有（多套） | 部分 | 是（40+） | 部分 | `langgraph` 强绑定；多套状态/运行时/工具/Skill 并存 | 是（重建） | **Pydantic AI** + MCP Python SDK + ARTEX 交互参考 | **重新设计** | P4 |
| 知识库（RAG） | 有（3 页） | 有（`knowledge/`） | 部分 | 是（10） | 部分 | 3 个管理端页面分散 | 是 | `pgvector` + `pypdf` 简化 3 表模型 | **重新设计** | P4 |
| ASR 评测 / FunASR 调优 / 说话人评测 | 有 | 有（26） | 部分 | 是（36） | 0 独立文件 | 仅单一评测域建 36 张表，极度膨胀 | 是（特色规则） | JiWER + pyannote.metrics + 统一评测结果协议 | **重新设计** | P5 |
| 旧版多套兼容层 / `lifecycle/` 补丁 / 历史视图 | 无 | 无 | 否 | 是（3+） | 无 | 多轮重构残留的兼容胶水代码 | 否 | — | **废弃** | P1（已清除） |

---

## 3. 必须保留的 11 项特色需求业务规则

在全量替换旧实现的同时，以下 11 项特色业务规则已完整登记，作为对应阶段（P2–P5）的验收必测基线：

1. **ASR 评测**：支持音频集样本管理、转写结果比对、基于 JiWER 计算 CER/WER 指标并落入统一 `test_results.metrics_json`（音频文件走对象存储，不再建 36 张表）。
2. **FunASR 参数调优**：支持热词、VAD、标点、模型参数组合的批量评测对比与最优参数记录（P5）。
3. **说话人评测**：支持多说话人标注与转写结果比对，基于 `pyannote.metrics` 计算 DER 等分离指标（P5）。
4. **Jenkins / Dagu / 云效流水线管理**：统一通过 `modules/automation/` + `integrations/` 对接外部流水线触发、状态拉取与构建记录追踪（P3）。
5. **Jenkins MCP SSE 及数组返回兼容**：MCP 客户端解析层保留 SSE `data:` 帧提取、JSON 数组结果兼容与构建号提取逻辑（P3/P4，参考旧提交 `eb3048a` 回归用例）。
6. **Git HTTP 仓库及分支管理**：采用纯 HTTP（Git Smart HTTP `info/refs?service=git-upload-pack`）查询远端分支，不依赖本机 shell `git ls-remote`，凭据 Fernet 加密存储（P3，参考旧提交 `4ded52b`）。
7. **飞书缺陷分享**：支持生成脱敏公开分享链接并推送飞书卡片通知，严格遵守公开页 CSP/no-store 安全头（P2）。
8. **缺陷解决状态回写**：支持缺陷状态闭环流转（待确认 → 处理中 → 已修复 → 已关闭/已拒绝）及关联回归测试结果自动回写状态（P2）。
9. **接口 Excel / OpenAPI / curl 导入**：保留 OpenAPI 3.x YAML/JSON（`yaml.safe_load`）、Excel 模板（`openpyxl`）与 curl 命令解析预览+确认导入双步流程（P2）。
10. **安全测试**：仅允许在项目已登记的 `authorized_targets`（且 `allow_active_scan=true`、非生产环境 `is_production=false`）上执行 OWASP ZAP 主动扫描（P3）。
11. **测试数据工厂**：复用 GeniusQA 7 个纯 Python 工具模块 + Faker 白名单方法，严禁 `eval`/`exec` 执行用户代码与生产环境写库（P3）。
