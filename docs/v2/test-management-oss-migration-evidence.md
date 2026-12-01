# 测试管理与业务场景体系：开源源码调研与迁移证据

## 1. 候选开源项目真实源码审查总览

所有允许克隆评估的候选项目均在隔离临时目录（`/tmp/oss_audit/`，不入仓库）完成真实源码浅克隆、固定 Commit 核验、许可证审查与模型/服务/API/测试质量评估；受限许可项目仅做元信息核验与产品/业务设计参考，严禁源码复制。

| 候选项目 | 固定 Commit | 许可证 | 主技术栈 | 源码审计结论 | 复用方式 |
| --- | --- | --- | --- | --- | --- |
| `jamofer/testjam` | `c23f6767d9577e2fad0050bfef88cd54b1cd69cc` | **MIT** | FastAPI + SQLAlchemy 2 + PostgreSQL + pytest（112 个测试文件） | 技术栈 100% 匹配，模型与导入服务清晰成熟；但重构前 V2 实际复用率偏低（<15%），本次已补齐真实复用 | `SOURCE_REUSE` |
| `QAbleHQ/Tesbo-Test-Manager` | `7cbbf52d918b8de97b6b7a1d203926ccc947320d` | **Apache-2.0** | NestJS (Node.js/TS) + Next.js | 后端为 NestJS（`Tesbo-Backend-Nest/src/modules/`），与平台 Python/FastAPI 主栈冲突，不可直接复用源码；其 `review-board` 与导入预览流程作产品设计参考 | 仅设计参考 |
| `kiwitcms/Kiwi` | —（禁止克隆复制） | **GPL-2.0** | Python / Django | 受限 GPL 传染性许可 + Django 框架冲突；仅参考「计划/用例/运行/覆盖追踪」业务模型设计 | 禁止复制（仅产品参考） |
| `metersphere/metersphere` | —（禁止克隆复制） | **FIT2CLOUD 双许可** | Java / Spring | 受限许可 + Java 技术栈冲突；仅参考「需求→测试点→用例、XMind 导图、可编排业务场景步骤与前置/清理」交互设计 | 禁止复制（仅产品参考） |

---

## 2. TestJam 实际源码复用比例审计（重构前 vs 重构后）

### 2.1 重构前审计发现的问题

重构前 `docs/source-migration-matrix.md` 虽声明 `test_management` 复用 TestJam（`models/testcase.py` 156 行、`case_revision.py` 30 行、`testplan.py` 38 行、`services/case_csv_import.py` 218 行、`routers/{cases,suites,testplans}.py` 共 1195 行），但实际落盘代码中：

1. `services/case_csv_import.py`（218 行）的树形套件路径解析 `_SuiteResolver`、分隔符嗅探 `_dialect`、编码回退 `_decode`、列别名映射 `COLUMN_ALIASES`、重复识别与行级错误报告**完全未复用**，仅手写了 25 行简陋的 Excel 读取；
2. 用例版本快照仅记录 4 个字段，缺失完整快照与回滚能力；
3. 套件树、用例复制、软删除回收站、覆盖率追踪均被过度压缩删除；
4. 所有逻辑堆砌在单个 725 行 `test_management/service.py` 中。

### 2.2 本次重构实际复用与扩展清单

- **来源仓库**：`https://github.com/jamofer/testjam`
- **固定 Commit**：`c23f6767d9577e2fad0050bfef88cd54b1cd69cc`（MIT License，`Copyright (c) 2019 Javier Moragón`）
- **真实复用并适配的核心代码**：
  1. `services/case_csv_import.py` → `backend/app/modules/test_management/services/import_export_service.py`：
     - 直接复用 `_SuiteResolver`（`Parent / Child` 路径自动查找/创建树形套件并缓存）、`_sniff_dialect`、`_decode_csv`、`COLUMN_ALIASES`、行级校验与重复检测模式；
     - 扩展支持 **Excel (.xlsx)**、**XMind (.xmind)**（`content.json` + `defusedxml` 解析 `content.xml`）、自定义 `field_mapping`、导入预览 `/import/preview`、重复策略（`skip`/`overwrite`/`create_new`）及部分成功策略（`partial_success`）。
  2. `models/{testcase,case_revision,testplan}.py` → `backend/app/modules/test_management/models.py` & `services/case_service.py`：
     - 补齐完整字段快照 `build_case_snapshot`、历史版本列表 `/revisions`、版本回滚 `/rollback/{target_version}`、用例复制 `/clone` 与树形套件查询 `/test-suites/tree`。
  3. `defusedxml` 安全解析 JUnit XML → 保留并归位至 `ImportExportService.import_junit_xml`。
- **自研补齐领域（`CUSTOM_REQUIRED`）**：
  - `requirement_service.py` / `point_service.py`：需求、树形测试范围、测试策略、测试点与全链路覆盖率矩阵；
  - `generation_service.py`：与 Agent Runtime 协作的测试点/用例生成批次、草稿重复识别、人工单条/批量审核与正式入库闭环；
  - `scenario_service.py`：可编排业务场景（步骤依赖、条件分支、数据准备、数据清理、全局业务断言、失败停止与版本快照），复用 `api_testing` 唯一受控 HTTP 执行内核与 `ExecutionService` 统一任务协议；
  - `recycle_bin_service.py`：8 类测试资产统一软删除回收站与恢复/清理契约。
