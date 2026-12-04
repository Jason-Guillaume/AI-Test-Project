# 统一导入导出契约与原生无损 XLSX 规范（U2）

## 1. 接口资产导入导出契约（`api_testing`）

### 1.1 支持格式与边界
- **支持格式**：OpenAPI 3.x / Swagger 2.0（`.json` / `.yaml` / `.yml`）、Postman Collection v2.x（`.json`）、cURL 文本或文件（`.txt` / `.curl` / `.sh`）。
- **安全边界**：单次载荷上限 **5 MB**（超限返回 `413`），单批最多 **1000** 条接口定义（超限返回 `400`）；畸形 cURL 引号由 `shlex.split` 捕获并返回 `400 INVALID_CURL`（不再触发 500）。
- **权限边界**：`preview` 要求项目 `viewer+` 且严格只读不落库；`import` 要求项目 `tester+`。

### 1.2 安全默认与防漂移确认
- **默认冲突策略**：`conflict_strategy` 默认为 `"skip"`（不覆盖已有接口定义），需显式选择 `"overwrite"` 才执行版本升级覆盖。
- **预览指纹防漂移**：`POST /projects/{project_id}/apis/import/preview` 返回基于项目 ID、文件内容 SHA-256、目录、标签、冲突策略与命中接口现有版本号计算的 `preview_fingerprint`。
- **确认校验**：`POST /projects/{project_id}/apis/import` 校验 `preview_fingerprint`；若预览后目标接口发生并发变更或重复提交过期指纹，返回 `409 IMPORT_PREVIEW_STALE`，前端提供「重新预览」按钮刷新差异。

### 1.3 OpenAPI 导出脱敏
- `GET /projects/{project_id}/apis/export` 支持按 `collection_id` 或 `api_ids` 范围导出标准 OpenAPI 3.0.3 JSON。
- 导出阶段自动剥离 `Authorization`、`Cookie`、`X-Api-Key`、`Token`、`Secret` 等敏感请求头与明文认证凭据。

---

## 2. 测试用例原生无损 XLSX 与多格式导入导出契约（`test_management`）

### 2.1 原生多工作表 XLSX 格式（`atp-cases-v2`）
- **三工作表结构**：
  1. `Meta`：记录 `format_version = "atp-cases-v2"`、导出时间戳与结构元信息。
  2. `Cases`：用例主表，含 `external_ref`、`suite_path`（`/` 分隔嵌套目录路径）、`title`、`case_type`、`priority`、`category`、`preconditions`、`expected_result`、`tags`、`sort_order`。
  3. `Steps`：步骤明细表，通过 `external_ref` 与 `step_no` 精确关联每条用例，完整保留有序 `action`、`expected`（单步预期）与 `data_ref`（数据引用）。
- **安全不恢复字段**：导入时**绝不**从文件恢复 `review_status`（统一重置为 `draft`）、系统主键 ID、创建人或项目归属，防止绕过评审与租户隔离。

### 2.2 公式注入防护与压缩炸弹边界
- **XLSX 纯文本写入**：所有用户文本单元格以 `cell.data_type = "s"` 且 `cell.number_format = "@"` 写入，底层 XML 产出 `<c t="inlineStr">`，**零 `<f>` 公式标签**；`=SUM(A1:A2)`、`+1+1`、`@cmd` 等字面量在 Excel 中不执行公式，且复导入后与原始字符串完全一致。
- **CSV 展示转义**：导出 CSV 使用 UTF-8 BOM 并通过 `sanitize_csv_cell` 对以 `= + - @ \t \r` 开头的单元加单引号保护。
- **文件安全边界**：严格拒绝已淘汰的 `.xls`（返回 `400`）；上传上限 **10 MB**（`413`）；ZIP 解压后总大小上限 **50 MB**、成员数上限 **200**、最大行数 **5000**；损坏归档返回 `400`。

### 2.3 旧格式兼容与缺陷修复
- **多工作表选择**：支持 `sheet_name` 参数及预览返回的 `available_sheets` 列表。
- **单表步骤预期隔离**：旧单表 XLSX/CSV 解析步骤时，整条用例 `expected_result` **绝不**污染各步骤的 `step.expected`。
- **同文件重名处理**：修复 `duplicate_strategy="overwrite"` 时批次内重复标题误覆盖问题。
- **范围导出与计数**：`GET /test-cases/export/count` 与 `GET /test-cases/export` 共享 `case_ids`、`suite_id`、`include_descendants`、`keyword`、`case_type`、`priority`、`review_status`、`include_archived=false` 过滤条件；另提供 `GET /test-cases/import/template?format=xlsx|csv` 下载标准模板。
- **有损格式透明提示**：导出 CSV 与 XMind 时在弹窗明确提示其为展示/评审交换格式，推荐使用原生双表 XLSX 实现无损往返。

---

## 3. 缺陷与知识库/脚本文件契约
- **缺陷导出**：`GET /projects/{project_id}/defects/export-excel` 支持与列表一致的状态/严重级别/优先级/关键词范围过滤，单元格同样采用公式安全文本写入。
- **知识库上传**：统一接入多文件 `FileDropQueue`，逐文件显示上传结果并支持失败项重试。
- **Web UI 认证态与脚本工作区**：支持拖拽/选择 `.json` 存储态文件及脚本文件单文件上传（<= 2MB）与本地下载。
