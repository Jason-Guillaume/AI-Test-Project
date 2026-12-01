# AI-Test-Project V2 工程编码与代码治理规范

> **适用范围**：本仓库全量后端（`backend/`）、前端（`frontend/`）、工程脚本（`scripts/`）与数据库迁移（`backend/alembic/`）。  
> **自动门禁入口**：`python3 scripts/quality_gate.py`（全本地执行，不依赖任何外部 CI 平台）。

---

## 1. 沟通与注释语言规范

- 对话回复、Commit Message、代码注释、模块 Docstring、接口错误提示、前端 UI 文案统一使用**中文**。
- 标识符、模块路径、数据库表/列名、API 字段名、错误码、第三方库名及 HTTP 状态码保持英文。
- 每个业务模块与服务文件顶部须有简洁的中文模块 Docstring，说明职责边界。

---

## 2. 命名规范（自动化门禁强制校验）

正式源码必须按照**业务领域、业务实体、业务动作、技术职责**命名。

### 2.1 禁止命名模式

正式源码目录（`backend/app/`、`backend/tests/`、`frontend/src/`、`scripts/`、新增 Alembic 迁移）严禁出现以下命名片段：

- 开发阶段名：`phase`、`p0`、`p1`、`p2`、`p3`、`p4`、`p5`、`p6`、`p7`、`p2p3`、`p4p5` 等。
- 无业务意义的顺序编号：`01`、`02`、`03`、`04`、`05` 等前缀或后缀。
- 临时/模糊命名：`new`、`old`、`final`、`temp`、`tmp`、`optimized`、`part1`、`part2`、`misc`、`utils2` 等。
- 不必要的中英文混合文件名。

### 2.2 数据库迁移文件命名

- 新建迁移文件必须使用「真实变更动作 + 业务实体」的纯英文 `snake_case` 命名，例如：`create_test_cases.py`、`add_project_member_indexes.py`、`add_foundation_soft_delete_indexes.py`。
- **严禁**直接修改已执行/已发布的 Alembic `revision`、`down_revision` 和历史迁移语义。历史已执行迁移在门禁中登记为例外，不得回溯篡改。

---

## 3. 代码规模与复杂度标准

| 指标 | 门禁上限 | 说明 |
| --- | ---: | --- |
| Python 手写业务文件（`backend/app/`、`scripts/`） | **<= 400 行** | 按业务领域/实体拆分，禁止机械切割 |
| Python 测试文件（`backend/tests/`） | **<= 500 行** | 按真实业务场景拆分独立测试文件 |
| React 页面文件（`domains/*/pages/*.tsx` / `*Page.tsx`） | **<= 300 行** | 按视图面板/表单弹窗拆分独立子组件 |
| React 组件文件（其他 `.tsx`） | **<= 250 行** | 单一职责、强类型 Props |
| TypeScript Hook（`use*.ts` / `hooks/*.ts`） | **<= 200 行** | 独立业务状态与副作用封装 |
| TypeScript 业务服务（其他 `.ts`） | **<= 300 行** | API 客户端与领域服务 |
| 普通函数（Python） | **<= 80 行** | 超过时提取具名辅助函数或领域方法 |
| 圈复杂度（McCabe CC） | **<= 15** | 通过 `ruff` C901 零业务豁免强制校验 |

### 例外登记原则

`scripts/quality_gate_exceptions.json` **仅允许**登记自动生成产物（如 `frontend/src/api/schema.d.ts`）。**严禁**为正式手写业务代码登记长期行数、复杂度或命名豁免，且门禁会自动校验豁免表中不存在已失效路径。

---

## 4. 模块化单体架构与依赖边界

后端目录结构统一为：

```text
backend/app/
  core/          # 公共内核：config, database, deps, errors, pagination, security, crypto,
                 #           redaction, soft_delete, storage, outbound_http, logging, contracts
  modules/
    system/      # 用户、认证、Token、组织、成员、审计日志（严禁反向依赖 projects 或业务模块）
    projects/    # 项目、成员、环境、凭据、授权目标、工作台概览
    execution/   # 全平台唯一 Job / TestRun / TestResult / Artifact 协议
    reports/     # 报告与公开分享协议
    api_testing/ # 接口资产与 OpenAPI 契约测试
    test_management/ # 测试套件、用例、计划、业务场景
    defects/     # 缺陷管理与外部分享反馈
    data_factory/ # 数据工厂与数据池
    mocking/     # HTTP Mock 规则
    web_testing/ # 受控 Playwright Web UI 自动化
    security_testing/ # 授权范围内安全扫描
    automation/  # 纯本地流水线 Runner 与 Git 仓库管理（严禁 Jenkins/Dagu/云效）
    knowledge/   # 项目级知识库与 RAG 检索
    agents/      # 唯一 Pydantic AI Agent Runtime、Skill 与 MCP 接入（严禁 LangGraph）
```

### 跨模块调用铁律

1. 严禁循环依赖（由 `import-linter` 在本地门禁中强制校验）。
2. `app.core` 不得在模块顶层导入任何 `app.modules.*`（仅允许在 FastAPI 依赖函数内做必要延迟解析，且逐步通过契约解耦）。
3. `app.modules.system` 严禁依赖 `app.modules.projects` 或任何下游业务模块。
4. 跨模块调用必须走明确服务接口或 `app.core.contracts`，禁止跨模块直接写入其他模块的 ORM 表。

---

## 5. 数据库、事务与软删除规范

1. 全平台唯一 `Base` 与 `SessionLocal` 定义在 `backend/app/core/database.py`。
2. 写操作由 Service 层统一管理事务边界（使用 `transaction_scope(db)` 或显式 `db.commit()`），Router 层禁止直接提交事务。
3. 软删除实体统一使用 `SoftDeleteMixin`（`deleted_at`），列表/详情默认使用 `active_only()` 过滤；删除与恢复均须写入审计日志。
4. 大文件、截图、Trace、执行日志一律走 `backend/app/core/storage.py` 受控文件存储（`Path.is_relative_to` 防路径穿越），数据库仅存元数据与 SHA-256。

---

## 6. 安全红线

1. **权限后端强制**：平台管理员接口使用 `require_platform_admin`；组织/项目接口分别校验 `require_org_role` / `resolve_project_context`；跨租户越权统一返 `404`，角色不足返 `403`。
2. **凭据加密与脱敏**：敏感凭据必须经 `encrypt_secret` 加密落库，响应仅返回 `masked_value`；所有审计日志 `detail` 经 `redact_sensitive_data` 自动脱敏，禁止明文密码/Token/密钥落库或入日志。
3. **防 SSRF**：所有外部出站 HTTP 请求必须走 `app.core.outbound_http.GuardedTransport` / `AsyncGuardedTransport`（DNS 解析校验 + IP Pinning + 禁止重定向）并校验项目 `AuthorizedTarget` 白名单。
4. **违禁依赖与能力红线**：禁止 `langgraph*`、`jiwer`、`funasr`、AI/ASR/说话人评测以及 Jenkins/Dagu/云效等外部 CI 集成。
5. **高风险 Agent 操作**：写操作与执行器调用必须校验 `ProjectContext` 并进入人工审批流，外部网页/MCP/RAG 内容一律视为不可信数据。

---

## 7. 本地自动化质量门禁清单

提交代码前必须运行并通过本地全量质量门禁：

```bash
python3 scripts/quality_gate.py
```

门禁涵盖：Ruff 格式/Lint/复杂度检查、ESLint、TypeScript 类型检查、文件命名与物理行数检查、Import Linter 依赖边界与循环依赖检查、无效导入与失效脚本检查、禁止依赖及许可证台账检查、pytest 全量回归、Alembic 升级/降级/空库初始化验证。
