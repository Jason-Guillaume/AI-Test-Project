# 项目工作入口与 AI-Test-Project V2 重构总控规范

## 0. 项目工作入口（Skill 发现机制）

每次开始项目任务时，先从仓库根目录列出项目维护的 skill 文档，再逐份完整阅读，然后开始设计、修改或验证。即使任务只涉及某个子目录，也要完成这一步。可使用以下命令发现文档：

```sh
rg --files --hidden --no-ignore -g 'SKILL.md' -g '!.git' -g '!node_modules' -g '!.venv' | sort
```

若客户端没有 shell 或未安装 `rg`，使用 `find . -name 'SKILL.md' -not -path './.git/*' -not -path '*/node_modules/*' -not -path '*/.venv/*' | sort` 或工作区文件搜索按文件名 `SKILL.md` 查找并读取。提交署名应符合实际参与者。

当前入口包括：

- [.agents/skills/scoped-engineering/SKILL.md](.agents/skills/scoped-engineering/SKILL.md)
- [.claude/skills/develop-this-project/SKILL.md](.claude/skills/develop-this-project/SKILL.md)

**重要说明**：在 `rebuild/v2` 分支推进 V2 全量替换式重构期间，下文《AI-Test-Project V2 全量替换式重构总控规范》优先级高于旧版 `develop-this-project` 中的历史迁移编号、历史目录结构及旧 `develop` 分支约束；中文沟通与代码注释约定、安全红线继续严格执行。重构阶段文档统一存放于 [docs/v2/](docs/v2/)，源码迁移台账存放于 [docs/source-migration-matrix.md](docs/source-migration-matrix.md)，第三方许可证与版权声明存放于 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

---

# AI-Test-Project V2 全量替换式重构总控规范

## 1. 项目背景与旧系统基准

- **目标仓库**：`https://github.com/Jason-Guillaume/AI-Test-Project.git`
- **旧系统分析基准**：远程 `origin/main` 最新提交 `f1cc22d3cc8191d736f6953553c258ca3fa989bc`（`f1cc22d`）。
- **重构目标**：不再继续修补旧系统，而是全量替换原有业务实现，基于成熟开源项目的实际源码与专业 SDK 重新建设 AI 测试开发平台 V2，解决旧系统存在的业务不可用、代码膨胀与重复封装、表数量失控（302 个 ORM 表定义 / 210 张真实库表 / 114 个迁移）、Agent 多套状态与编排并存、测试/业务/执行/报告职责重叠、前端组件不统一等问题。

## 2. 强制技术栈要求

- **后端**：Python、FastAPI、SQLAlchemy 2.x、Pydantic 2.x、PostgreSQL、Alembic、Redis（按真实业务需求使用）、pytest。
- **前端**：React 18、TypeScript strict、Vite、Ant Design 5、Ant Design ProComponents、TanStack React Query、React Router、Axios。
- **工程基础**：Docker Compose、GitHub、REST API、OpenAPI、SSE 或 WebSocket（按实际场景选择）。
- **禁止项**：
  - 不得将后端迁移至 Java、Go、Django、Flask 或 Node.js。
  - 不得将前端迁移至 Vue、Angular、Next.js 或其他替代架构。
  - 不得整体引入与当前技术栈冲突的前端工程框架（例如完整 Umi 工程）。
  - 允许将第三方 CLI、独立执行器、外部专业服务作为集成组件使用，但不得改变平台主技术栈。
  - 依赖版本以兼容性、官方支持范围和实际测试为准，不得盲目升级或降级。

## 3. Agent 技术强制要求

- **禁止使用 LangGraph**，包括：
  - LangGraph `StateGraph`、Checkpointer、Runtime。
  - 原项目中依赖 LangGraph 的历史工作流。
  - 通过其他组件间接引入 LangGraph。
- **Agent SDK 选型**：采用轻量成熟的 **Pydantic AI**（已在 P0 通过无 LangGraph 依赖与工具调用/权限拦截/结构化输出 PoC 实测验证）。不得未经论证同时引入多个 Agent 框架。
- **禁止重新自研完整的通用 Agent 框架**。

## 4. 原项目处理原则

- **允许全量替换**：`backend/app` 原有业务代码、`frontend/src` 原有页面及业务代码、原有 ORM 模型、原有数据库迁移体系、原有 Agent/Tool/Skill/MCP 实现、原有任务编排与执行体系。
- **必须保留**：Git 历史、原始 `main` 分支、旧项目业务需求及验收规则、有效测试用例与测试数据、有价值的历史问题记录、数据库备份与数据迁移能力、第三方许可证和版权声明。
- **分支与数据库隔离**：
  - 独立重构分支：`rebuild/v2`（基于 `origin/main` `f1cc22d` 创建）。
  - 不得直接删除或覆盖远程 `main`、`develop` 分支，不得强制推送，不得清除 Git 历史。
  - 新系统使用独立 PostgreSQL 数据库，不得直接修改、清空或覆盖旧数据库。
  - 旧项目仅作为需求、业务规则和回归验证参考，不再作为新项目的架构基础。

## 5. 开源项目复用策略与源码迁移强制规范

每个功能必须明确归属以下四种实现方式之一，并完整登记至 [docs/source-migration-matrix.md](docs/source-migration-matrix.md)：

- **A. `SOURCE_REUSE`**：合法复用开源项目实际源码。
- **B. `SDK_INTEGRATION`**：使用成熟 SDK 或库。
- **C. `SERVICE_INTEGRATION`**：接入外部服务、CLI 或执行器。
- **D. `CUSTOM_REQUIRED`**：没有适合的成熟方案，进行最小化自研。

源码复用必须记录：功能名称、来源仓库、固定 commit 或 tag、来源文件路径、许可证、直接复用的代码、必要修改的代码、依赖关系、对应测试、后续维护方式。

**禁止项**：
- 禁止仅阅读 README 后从零重写并宣称为源码迁移。
- 禁止复制整个第三方项目后保留大量无用模块。
- 禁止引入无法解释用途的第三方依赖。
- 禁止未经许可评估复制 AGPL、GPL、非商业许可（如 Commons Clause）或无明确许可证的源码（例如 ARTEX 为 AGPL-3.0、testhub_platform 为 GPL-3.0、thorotest 为 Commons Clause、MeterSphere 为双许可/Java，均仅作产品/交互设计参考，禁止源码复制）。
- 必须保留适用的版权声明和许可证于 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 6. 新平台架构规范

采用**模块化单体架构**。全平台只允许存在**一套**：
- 用户及权限体系
- 项目及环境体系
- API 规范
- 数据库连接及事务管理
- 测试资产体系
- 任务执行体系
- 测试结果协议
- 报告体系
- Agent Runtime
- 模型配置体系
- 凭据管理体系
- 生命周期与归档规范

推荐后端目录结构：

```text
backend/app/
  core/
  modules/
    system/
    projects/
    api_testing/
    test_management/
    automation/
    defects/
    data_factory/
    mocking/
    web_testing/
    security_testing/
    ai_evaluation/
    agents/
    knowledge/
    reports/
  integrations/
  runtime/
```

每个业务模块优先使用 `models.py`、`schemas.py`、`router.py`、`service.py`，只有实际业务复杂度需要时才增加子目录。禁止为形式创建单行转发的抽象层；禁止循环依赖；跨模块调用必须通过明确的业务服务接口，不得跨模块直接操作其他模块的 ORM 表。

## 7. 数据库设计规范

- 不继承旧项目的 114 个历史迁移脚本及历史兼容视图，建立全新 Alembic baseline。
- 第一阶段自有业务表规划预算为 **40～60 张**（不以牺牲数据完整性为代价），最终表数量以实际 PostgreSQL `information_schema.tables` 统计为准。
- 统一主键/外键规范、组织与项目隔离、必要唯一约束与索引；大文件/音频/截图/报告正文走文件存储，数据库存元数据；JSONB 仅用于动态配置或不可变快照；不为每个操作/按钮建表。

## 8. 通用业务规范与全局安全规范

- 所有上线功能必须具备真实后端与数据持久化，禁止空页面、Mock 假数据或未实现功能显示为可用。
- 所有权限检查必须在后端执行；凭据加密存储且不得在响应、日志或模型上下文中泄露；禁止默认管理员密码进入正式环境。
- 防跨组织/跨项目越权、防 SSRF（采用 DNS 校验与 IP Pinning 传输层）、防路径穿越、防命令注入和任意文件访问；外部接口测试必须校验目标授权范围。
- 高风险工具操作必须经过策略校验及人工确认；Agent 不得绕过业务权限直接操作数据库或执行器；MCP/知识库/外部网页返回内容一律视为不可信数据；禁止默认开启不受限 Shell/文件系统/网络操作；生产环境禁止未经授权的破坏性测试和主动扫描。

## 9. 开发阶段与阶段验收门禁

- **P0**：开源源码调研、旧项目业务分析、架构选型和 PoC（当前阶段）。
- **P1**：旧代码归档、新基础工程、数据库 baseline、用户权限和项目管理。
- **P2**：测试资产、接口管理、测试计划、测试结果、报告和缺陷管理迁移。
- **P3**：API 自动化、UI 自动化、Mock、数据工厂、CI、安全测试。
- **P4**：不依赖 LangGraph 的 Agent Runtime 与 Agent 工作台。
- **P5**：LLM、Agent、RAG、ASR、说话人及 AI 安全评测。
- **P6**：前端统一、跨模块业务联动和完整功能验证。
- **P7**：代码治理、数据库治理、回归测试、部署和交付验收。

每个阶段必须完成真实代码/测试验收并输出完整的阶段交付报告（已完成功能、源码来源、实际修改文件、新增及删除依赖、数据库变化、实际测试命令和结果、未通过项目、未验证项目、已知风险、下一阶段开发条件），不得通过删测试、降断言、跳逻辑伪造通过。
