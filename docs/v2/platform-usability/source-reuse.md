# 开源复用、依赖台账与许可证合规审查（U0–U7）

本阶段坚持**“先复用平台既有库与组件，最小化新增依赖，严格审查许可证”**原则。

---

## 1. 第三方依赖变更汇总

| 端侧 | 新增外部包 | 复用既有核心依赖 | 许可证 | 合规结论 |
| --- | --- | --- | --- | --- |
| **后端（Python）** | **0 个** | `FastAPI` (MIT)、`SQLAlchemy 2.x` (MIT)、`Pydantic 2.x` (MIT)、`openpyxl` (MIT)、`PyYAML` (MIT)、`shlex`/`zipfile`/`csv` (PSF) | MIT / PSF | 合规，无 GPL/AGPL/Commons Clause 风险 |
| **前端（TypeScript）** | **0 个** | `React 18` (MIT)、`Ant Design 5` (MIT)、`@tanstack/react-query` (MIT)、`@dnd-kit/core` + `@dnd-kit/sortable` (MIT)、`@xyflow/react` (MIT)、`@monaco-editor/react` (MIT)、`Playwright` (Apache-2.0) | MIT / Apache-2.0 | 合规，零新增第三方包 |

---

## 2. 内部复用组件与契约沉淀

为杜绝各领域页面重复造轮子与行为漂移，本次抽象并复用了以下 5 个跨领域共享原语：

1. **`frontend/src/shared/lib/fileDownload.ts`**：统一 Blob 下载（强制 `URL.revokeObjectURL` 防内存泄漏）、CSV 生成（UTF-8 BOM + 公式字符 `= + - @ \t \r` 注入转义）及剪贴板安全降级复制 `copyTextWithFallback`。
2. **`frontend/src/shared/components/FileDropQueue.tsx`**：统一 AntD `Upload.Dragger` 拖拽与点击上传队列，内置扩展名白名单、体积上限校验、逐项移除与状态回显，复用于接口导入、用例导入、知识库文档上传与 Web UI 认证态 JSON 导入。
3. **`frontend/src/shared/components/RemoteResourceSelect.tsx`**：统一防抖远端搜索 + 服务端分页“加载更多”选择器，复用于业务场景接口绑定、组织成员添加等突破 100 条首页限制的资源选择场景。
4. **`frontend/src/shared/components/KeyValueEditor.tsx`**：统一可勾选 Key-Value 表格、变量占位符快捷插入、批量 `Key: Value` 粘贴与 JSON 视图可逆切换组件，复用于接口 Query、Headers 与 Form/Multipart Body。
5. **`backend/app/modules/test_management/services/native_workbook.py`**：统一原生双表 XLSX 序列化/反序列化、公式安全纯文本单元写入（`data_type="s"`, `number_format="@"`）与压缩炸弹/大小/行数校验。

---

## 3. 违禁能力与许可证门禁复核

- 已通过 `python3 scripts/quality_gate.py` 第 6 项「禁止依赖与许可证台账」自动检查：
  - 未引入 `langgraph*`、`jiwer`、`funasr`、`jenkins`、`dagu` 等禁止依赖。
  - 未复制 ARTEX、TestHub、Thorotest、MeterSphere 或任何 AGPL/GPL/无许可证源码。
  - `THIRD_PARTY_NOTICES.md` 与 `docs/source-migration-matrix.md` 保持完整一致。
