// 缺陷 Excel 导入弹窗。
// 复用测试用例 Excel 导入的上传预览交互模式：
// 1. 展示目标项目、1–100 条单次上限和空白模板下载；
// 2. 上传无宏 .xlsx 后自动识别工作表与非标准表头，展示列映射校验、样例数据、未知列提示、
//    文件内重复提示、历史同内容批次提示与逐行错误，并支持手工调整列映射与按新单忽略已有缺陷 ID；
// 3. 存在错误时整批留在预览，禁止确认；全部通过后单事务确认并返回批次编号与各行缺陷 ID。
//
// 未接入：不支持按缺陷 ID 更新存量缺陷，不支持 .xls / .xlsm / CSV 导入。
import { useEffect, useRef, useState } from 'react';
import {
  Alert, App, Button, Checkbox, Collapse, Descriptions, Modal, Select, Space, Table, Tag, Typography, Upload,
} from 'antd';
import type { UploadFile } from 'antd';
import { DownloadOutlined, InboxOutlined } from '@ant-design/icons';
import { bugsApi, parseBlobApiError, triggerBlobDownload } from '@/features/defects/api/defects';
import type {
  DefectImportColumnMapping,
  DefectImportConfirmResponse,
  DefectImportPreviewItem,
  DefectImportPreviewResponse,
} from '@/features/defects/contracts';
import { getErrorMessage } from '@/shared/api/client';
import { CATEGORY_COLOR, PRIORITY_COLOR, PRIORITY_LABELS, SEVERITY_COLOR } from './constants';

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const SEVERITY_TEXT: Record<number, string> = { 1: '低', 2: '中', 3: '高', 4: '严重' };
const IGNORE_FIELD_VALUE = '__ignore__';

// 可导入的目标业务字段下拉选项，与后端 IMPORT_COLUMNS 保持一致。
const IMPORT_FIELD_OPTIONS: Array<{ value: string; label: string }> = [
  { value: IGNORE_FIELD_VALUE, label: '忽略此列（不导入）' },
  { value: 'title', label: '标题（必填）' },
  { value: 'category', label: '前后端划分' },
  { value: 'description', label: '描述' },
  { value: 'steps_to_reproduce', label: '复现步骤' },
  { value: 'expected_result', label: '预期结果' },
  { value: 'actual_result', label: '实际结果' },
  { value: 'severity', label: '严重度' },
  { value: 'priority', label: '优先级' },
  { value: 'environment', label: '发现环境' },
  { value: 'affected_version', label: '影响版本' },
  { value: 'api_method', label: '请求方法（仅接口）' },
  { value: 'api_url', label: '请求地址（仅接口）' },
  { value: 'api_request_headers', label: '请求头（仅接口）' },
  { value: 'api_request_body', label: '请求体（仅接口）' },
  { value: 'api_response', label: '实际响应结果（仅接口）' },
];

// 表头匹配方式标签展示配置。
const MATCH_TYPE_META: Record<DefectImportColumnMapping['match_type'], { color: string; label: string }> = {
  exact: { color: 'green', label: '精确匹配' },
  alias: { color: 'blue', label: '智能匹配' },
  manual: { color: 'purple', label: '手动指定' },
  unmapped: { color: 'default', label: '未识别' },
};

export interface DefectExcelImportModalProps {
  open: boolean;
  projectId: number;
  projectName?: string;
  onClose: () => void;
  onImported: () => void;
}

/**
 * 缺陷 Excel 导入弹窗组件。
 *
 * 会发请求：
 * - 点击「下载空白模板」调用 GET /bugs/import-template；
 * - 点击「上传并预览」调用 POST /bugs/import-preview；
 * - 点击「确认导入」调用 POST /bugs/import-confirm。
 * 失败呈现：message.error 展示服务端中文错误；预览错误留在弹窗内逐行定位。
 */
export function DefectExcelImportModal({
  open,
  projectId,
  projectName,
  onClose,
  onImported,
}: DefectExcelImportModalProps) {
  const { message } = App.useApp();
  const [file, setFile] = useState<File | null>(null);
  const [fileList, setFileList] = useState<UploadFile[]>([]);
  const [downloading, setDownloading] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [preview, setPreview] = useState<DefectImportPreviewResponse | null>(null);
  const [selectedSheet, setSelectedSheet] = useState<string | undefined>(undefined);
  const [manualMapping, setManualMapping] = useState<Record<string, string | null>>({});
  const [mappingDirty, setMappingDirty] = useState(false);
  const [mappingExpanded, setMappingExpanded] = useState(false);
  const [ignoreExistingBugId, setIgnoreExistingBugId] = useState(false);
  const [confirmDuplicate, setConfirmDuplicate] = useState(false);
  const [receipt, setReceipt] = useState<DefectImportConfirmResponse | null>(null);
  const lastRejected = useRef<{ reason: string; at: number } | null>(null);

  /** 清空已选文件、工作表/列映射状态、预览快照与确认回执。 */
  const clearSelection = () => {
    setFile(null);
    setFileList([]);
    setPreview(null);
    setSelectedSheet(undefined);
    setManualMapping({});
    setMappingDirty(false);
    setMappingExpanded(false);
    setIgnoreExistingBugId(false);
    setConfirmDuplicate(false);
    setReceipt(null);
  };

  /** 拒绝非法文件并做 500ms 防抖提示，避免拖拽事件重复弹窗。 */
  const rejectFile = (reason: string) => {
    clearSelection();
    const prev = lastRejected.current;
    if (prev?.reason !== reason || Date.now() - prev.at > 500) {
      message.error(reason);
    }
    lastRejected.current = { reason, at: Date.now() };
    return Upload.LIST_IGNORE;
  };

  // 每次打开弹窗或切换项目时重置局部状态，避免把旧项目的预览带到新项目。
  useEffect(() => {
    if (!open) return;
    setFile(null);
    setFileList([]);
    setPreview(null);
    setSelectedSheet(undefined);
    setManualMapping({});
    setMappingDirty(false);
    setMappingExpanded(false);
    setIgnoreExistingBugId(false);
    setConfirmDuplicate(false);
    setReceipt(null);
    lastRejected.current = null;
  }, [open, projectId]);

  /** 下载当前项目的空白缺陷导入模板。 */
  const handleDownloadTemplate = async () => {
    setDownloading(true);
    try {
      const { blob, filename } = await bugsApi.downloadImportTemplate(projectId);
      triggerBlobDownload(blob, filename);
      message.success('空白模板已开始下载');
    } catch (error) {
      const parsed = await parseBlobApiError(error, '模板下载失败');
      message.error(parsed.message);
    } finally {
      setDownloading(false);
    }
  };

  /** 上传文件并按当前工作表、列映射及已有 ID 策略请求服务端预览校验。 */
  const runPreview = async (overrides?: {
    sheetName?: string;
    mapping?: Record<string, string | null>;
    ignoreBugId?: boolean;
  }) => {
    if (!file) return;
    const nextSheet = overrides && 'sheetName' in overrides ? overrides.sheetName : selectedSheet;
    const nextMapping = overrides && 'mapping' in overrides ? (overrides.mapping ?? {}) : manualMapping;
    const nextIgnoreBugId = overrides && 'ignoreBugId' in overrides ? Boolean(overrides.ignoreBugId) : ignoreExistingBugId;

    setPreviewing(true);
    setReceipt(null);
    setConfirmDuplicate(false);
    try {
      const result = await bugsApi.previewImport(projectId, file, {
        sheet_name: nextSheet,
        column_mapping: nextMapping,
        ignore_existing_bug_id: nextIgnoreBugId,
      });
      setPreview(result);
      setSelectedSheet(result.sheet_name ?? undefined);
      setMappingDirty(false);
      // 存在表头级错误、智能别名匹配或未识别列时自动展开映射核对面板。
      const needsAttention = result.errors.some((err) => err.row <= 1)
        || result.column_mappings.some((col) => col.match_type !== 'exact');
      setMappingExpanded(needsAttention);
      if (result.errors.length > 0) {
        message.warning(`发现 ${result.errors.length} 项错误，可调整列映射或修正文件后重新校验`);
      } else {
        message.success(`校验通过，共 ${result.valid_rows} 条待新建缺陷`);
      }
    } catch (error) {
      message.error(getErrorMessage(error, '预览失败'));
    } finally {
      setPreviewing(false);
    }
  };

  /** 首次上传预览：重置手工覆盖，按工作簿自动识别表头。 */
  const handlePreview = () => {
    setSelectedSheet(undefined);
    setManualMapping({});
    setIgnoreExistingBugId(false);
    void runPreview({ sheetName: undefined, mapping: {}, ignoreBugId: false });
  };

  /** 切换工作表后清空旧列映射并立即重新预览。 */
  const handleSheetChange = (nextSheet: string) => {
    setSelectedSheet(nextSheet);
    setManualMapping({});
    setMappingDirty(false);
    void runPreview({ sheetName: nextSheet, mapping: {} });
  };

  /** 修改单列映射目标并标记待重新校验，防止确认过期的预览快照。 */
  const handleColumnMappingChange = (columnIndex: number, nextValue: string) => {
    const key = String(columnIndex);
    setManualMapping((prev) => ({
      ...prev,
      [key]: nextValue === IGNORE_FIELD_VALUE ? null : nextValue,
    }));
    setMappingDirty(true);
  };

  /** 恢复为系统自动识别表头并立即重新校验。 */
  const handleResetMapping = () => {
    setManualMapping({});
    setMappingDirty(false);
    void runPreview({ mapping: {} });
  };

  /** 切换是否忽略已有缺陷 ID 并立即重新预览。 */
  const handleToggleIgnoreBugId = (checked: boolean) => {
    setIgnoreExistingBugId(checked);
    void runPreview({ ignoreBugId: checked });
  };

  /** 确认整批导入：仅在预览无误且存在有效 preview_token 时允许调用。 */
  const handleConfirm = async () => {
    if (!preview?.preview_token || confirming) return;
    setConfirming(true);
    try {
      const result = await bugsApi.confirmImport({
        project_id: projectId,
        preview_token: preview.preview_token,
        confirm_duplicate: confirmDuplicate,
      });
      setReceipt(result);
      message.success(
        result.replayed
          ? `该预览已导入（批次 #${result.batch_id}），已返回原回执`
          : `导入成功：批次 #${result.batch_id}，共新建 ${result.created_count} 条缺陷`,
      );
      // 写入成功后通知父页面刷新缺陷列表、队列计数与质量统计。
      onImported();
    } catch (error) {
      message.error(getErrorMessage(error, '确认导入失败，整批已回滚未写入'));
    } finally {
      setConfirming(false);
    }
  };

  const needsDuplicateAck = preview?.recent_matching_batch != null;
  const canConfirm = Boolean(
    preview
    && preview.preview_token
    && preview.errors.length === 0
    && preview.valid_rows > 0
    && !mappingDirty
    && (!needsDuplicateAck || confirmDuplicate)
    && !receipt,
  );
  const mappedImportableCount = preview
    ? preview.column_mappings.filter((col) => Boolean(col.target_field && !col.target_field.startsWith('__'))).length
    : 0;

  return (
    <Modal
      title="导入缺陷（Excel）"
      open={open}
      onCancel={onClose}
      width={980}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={onClose}>{receipt ? '完成并关闭' : '取消'}</Button>
          {!receipt && (
            <Button
              type="primary"
              loading={confirming}
              disabled={!canConfirm || previewing}
              onClick={handleConfirm}
            >
              确认导入{preview?.valid_rows ? `（新建 ${preview.valid_rows} 条）` : ''}
            </Button>
          )}
        </Space>
      }
    >
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Descriptions size="small" bordered column={2}>
          <Descriptions.Item label="目标项目">
            {projectName ? `${projectName}（#${projectId}）` : `项目 #${projectId}`}
          </Descriptions.Item>
          <Descriptions.Item label="单次上限">每次 1–100 条（仅新建，初始状态为「待确认」）</Descriptions.Item>
          <Descriptions.Item label="文件要求" span={2}>
            无宏 Excel 工作簿（.xlsx），最大 5 MiB；不强制要求表头与模板完全一致，支持自动识别常见别名并在下方手动调整列映射，禁止公式单元格。
          </Descriptions.Item>
        </Descriptions>

        <Space wrap>
          <Button
            icon={<DownloadOutlined />}
            loading={downloading}
            onClick={handleDownloadTemplate}
          >
            下载空白模板（.xlsx）
          </Button>
          <Typography.Text type="secondary">
            模板含「缺陷明细」「填写说明」两张表，示例放在说明页避免误导入。
          </Typography.Text>
        </Space>

        <Upload.Dragger
          accept=".xlsx"
          multiple={false}
          disabled={previewing || confirming}
          showUploadList={false}
          fileList={fileList}
          beforeUpload={(next, batch) => {
            if (batch.length > 1) return rejectFile('一次只能选择一个 .xlsx 文件，请重新选择');
            if (!next.name.toLowerCase().endsWith('.xlsx')) return rejectFile('仅支持无宏 .xlsx 文件，请转换后上传');
            if (next.size > MAX_UPLOAD_BYTES) return rejectFile('文件超过 5 MiB 上限，请拆分后重新上传');
            setFile(next);
            setFileList([{ uid: next.uid, name: next.name, status: 'done' }]);
            setPreview(null);
            setSelectedSheet(undefined);
            setManualMapping({});
            setMappingDirty(false);
            setMappingExpanded(false);
            setIgnoreExistingBugId(false);
            setConfirmDuplicate(false);
            setReceipt(null);
            lastRejected.current = null;
            return false;
          }}
          onDrop={(event) => {
            const dropped = Array.from(event.dataTransfer.files);
            if (dropped.length > 1) return rejectFile('一次只能拖入一个 .xlsx 文件');
            const candidate = dropped[0];
            if (!candidate) return;
            if (!candidate.name.toLowerCase().endsWith('.xlsx')) return rejectFile('仅支持无宏 .xlsx 文件');
            if (candidate.size > MAX_UPLOAD_BYTES) return rejectFile('文件超过 5 MiB 上限');
          }}
        >
          <p className="ant-upload-drag-icon"><InboxOutlined /></p>
          <p className="ant-upload-text">点击选择或将 .xlsx 文件拖到此处</p>
          <p className="ant-upload-hint">
            支持 Excel / WPS / Google 表格导出的无宏 .xlsx；存在错误时整批留在预览，修正后重新上传即可。
          </p>
        </Upload.Dragger>

        {file && (
          <Space wrap>
            <Tag color="blue">{file.name}</Tag>
            <Button type="link" size="small" disabled={previewing || confirming} onClick={clearSelection}>
              移除文件
            </Button>
            <Button type="primary" loading={previewing} disabled={confirming} onClick={handlePreview}>
              上传并预览
            </Button>
          </Space>
        )}

        {receipt && (
          <Alert
            type="success"
            showIcon
            message={`导入完成 · 批次 #${receipt.batch_id}（新建 ${receipt.created_count} 条${receipt.replayed ? '，重试回放' : ''}）`}
            description={
              <Table
                size="small"
                pagination={{ pageSize: 5, hideOnSinglePage: true }}
                rowKey={(row) => `${row.excel_row}-${row.bug_id}`}
                dataSource={receipt.items}
                columns={[
                  { title: 'Excel 行号', dataIndex: 'excel_row', width: 100, render: (v: number) => `第 ${v} 行` },
                  { title: '新建缺陷 ID', dataIndex: 'bug_id', width: 120, render: (v: number) => <Tag color="green">#{v}</Tag> },
                  { title: '标题', dataIndex: 'title' },
                ]}
              />
            }
          />
        )}

        {preview && !receipt && (
          <Space direction="vertical" size="small" style={{ width: '100%' }}>
            <Alert
              type={preview.errors.length > 0 ? 'error' : 'success'}
              showIcon
              message={
                preview.errors.length > 0
                  ? `预览发现 ${preview.errors.length} 项错误（共 ${preview.total_rows} 行，通过 ${preview.valid_rows} 行），请调整列映射或修正文件后重新校验`
                  : `校验通过：共 ${preview.valid_rows} 条待新建缺陷（所有记录均标记为「新建」，进入待确认队列）`
              }
            />

            {preview.available_sheets.length > 1 && (
              <Space wrap>
                <Typography.Text strong>解析工作表：</Typography.Text>
                <Select
                  size="small"
                  style={{ minWidth: 200 }}
                  value={selectedSheet ?? preview.sheet_name ?? undefined}
                  disabled={previewing || confirming}
                  options={preview.available_sheets.map((name) => ({ value: name, label: name }))}
                  onChange={handleSheetChange}
                />
                <Typography.Text type="secondary">切换工作表将重新识别表头与校验数据</Typography.Text>
              </Space>
            )}

            {(preview.has_existing_bug_id_errors || ignoreExistingBugId) && (
              <Alert
                type="warning"
                showIcon
                message="检测到文件中包含已有「缺陷 ID」（如从其他环境导出的表格）"
                description={
                  <Space direction="vertical" size="small">
                    <Typography.Text>
                      为防止误把导出文件当成批量更新，默认拦截含已有缺陷 ID 的行；如需把这些记录作为新缺陷复制到当前项目，可直接勾选下方选项，无需手动修改 Excel。
                    </Typography.Text>
                    <Checkbox
                      checked={ignoreExistingBugId}
                      disabled={previewing || confirming}
                      onChange={(event) => handleToggleIgnoreBugId(event.target.checked)}
                    >
                      忽略原有「缺陷 ID」，全部按新缺陷复制导入
                    </Checkbox>
                  </Space>
                }
              />
            )}

            {preview.column_mappings.length > 0 && (
              <Collapse
                size="small"
                activeKey={mappingExpanded ? ['column-mapping'] : []}
                onChange={(keys) => setMappingExpanded(Array.isArray(keys) ? keys.includes('column-mapping') : keys === 'column-mapping')}
                items={[
                  {
                    key: 'column-mapping',
                    label: (
                      <Space wrap size="small">
                        <Typography.Text strong>表头字段映射校验</Typography.Text>
                        <Tag color={mappedImportableCount > 0 ? 'blue' : 'orange'}>
                          已映射 {mappedImportableCount} / {preview.column_mappings.length} 列
                        </Tag>
                        {mappingDirty && <Tag color="gold">有未应用修改</Tag>}
                      </Space>
                    ),
                    children: (
                      <Space direction="vertical" size="small" style={{ width: '100%' }}>
                        <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                          <Typography.Text type="secondary">
                            表头无需与模板完全一致；核对样例数据后，可将任意列手动指定到目标字段或设为忽略。
                          </Typography.Text>
                          <Space wrap>
                            {Object.keys(manualMapping).length > 0 && (
                              <Button
                                size="small"
                                disabled={previewing || confirming}
                                onClick={handleResetMapping}
                              >
                                恢复自动识别
                              </Button>
                            )}
                            <Button
                              size="small"
                              type={mappingDirty ? 'primary' : 'default'}
                              loading={previewing}
                              disabled={confirming}
                              onClick={() => void runPreview()}
                            >
                              应用列映射并重新校验
                            </Button>
                          </Space>
                        </Space>
                        <Table<DefectImportColumnMapping>
                          size="small"
                          rowKey={(col) => col.column_index}
                          pagination={false}
                          scroll={{ x: 760, y: 240 }}
                          dataSource={preview.column_mappings}
                          columns={[
                            { title: '列', dataIndex: 'column_letter', width: 56 },
                            { title: 'Excel 原始表头', dataIndex: 'source_header', width: 168, ellipsis: true },
                            {
                              title: '识别方式',
                              dataIndex: 'match_type',
                              width: 96,
                              render: (matchType: DefectImportColumnMapping['match_type']) => {
                                const meta = MATCH_TYPE_META[matchType];
                                return <Tag color={meta.color}>{meta.label}</Tag>;
                              },
                            },
                            {
                              title: '样例数据',
                              dataIndex: 'sample_values',
                              ellipsis: true,
                              render: (vals: string[]) => (vals.length > 0 ? vals.join(' | ') : <Typography.Text type="secondary">-</Typography.Text>),
                            },
                            {
                              title: '映射到系统字段',
                              key: 'target_field',
                              width: 220,
                              render: (_, col) => {
                                const key = String(col.column_index);
                                const hasOverride = Object.prototype.hasOwnProperty.call(manualMapping, key);
                                const currentValue = hasOverride
                                  ? (manualMapping[key] ?? IGNORE_FIELD_VALUE)
                                  : (col.target_field ?? IGNORE_FIELD_VALUE);
                                // 只读系统列在未被手工改写前展示其只读含义，但下拉仍允许改选为忽略或业务字段。
                                const isSystemField = !hasOverride && Boolean(col.target_field?.startsWith('__'));
                                const options = isSystemField && col.target_field
                                  ? [
                                      {
                                        value: col.target_field,
                                        label: `系统列：${col.target_label ?? col.target_field}（不写入）`,
                                        disabled: true,
                                      },
                                      ...IMPORT_FIELD_OPTIONS,
                                    ]
                                  : IMPORT_FIELD_OPTIONS;
                                return (
                                  <Select
                                    size="small"
                                    style={{ width: '100%' }}
                                    value={currentValue}
                                    disabled={previewing || confirming}
                                    options={options}
                                    onChange={(val) => handleColumnMappingChange(col.column_index, val)}
                                  />
                                );
                              },
                            },
                          ]}
                        />
                      </Space>
                    ),
                  },
                ]}
              />
            )}

            {mappingDirty && (
              <Alert
                type="warning"
                showIcon
                message="列映射已调整，请先点击「应用列映射并重新校验」生成最新预览后再确认导入"
              />
            )}

            {preview.warnings.map((warn, idx) => (
              <Alert key={`warn-${idx}`} type="info" showIcon message={warn} />
            ))}

            {preview.duplicate_warnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`检测到 ${preview.duplicate_warnings.length} 组文件内重复项（同一项目允许重复，可按需修改后重传或直接新建）`}
                description={
                  <ul style={{ margin: 0, paddingLeft: 18 }}>
                    {preview.duplicate_warnings.map((dup, idx) => (
                      <li key={`dup-${idx}`}>{dup.message}</li>
                    ))}
                  </ul>
                }
              />
            )}

            {preview.recent_matching_batch && (
              <Alert
                type="warning"
                showIcon
                message={`该文件内容与历史成功批次 #${preview.recent_matching_batch.batch_id} 一致`}
                description={
                  <Space direction="vertical" size="small">
                    <Typography.Text>
                      上次由 {preview.recent_matching_batch.created_by_username ?? '未知用户'} 于{' '}
                      {preview.recent_matching_batch.committed_at
                        ? new Date(preview.recent_matching_batch.committed_at).toLocaleString()
                        : '-'}{' '}
                      新建 {preview.recent_matching_batch.created_count} 条（文件：{preview.recent_matching_batch.file_name}）。
                    </Typography.Text>
                    <Checkbox
                      checked={confirmDuplicate}
                      onChange={(event) => setConfirmDuplicate(event.target.checked)}
                    >
                      我已核对历史批次，确认仍要再次新建这 {preview.valid_rows} 条缺陷
                    </Checkbox>
                  </Space>
                }
              />
            )}

            {preview.errors.length > 0 && (
              <Alert
                type="error"
                showIcon
                message="逐行错误明细（存在错误时整批不会写入）"
                description={
                  <ul style={{ margin: 0, paddingLeft: 18, maxHeight: 200, overflowY: 'auto' }}>
                    {preview.errors.map((err, idx) => (
                      <li key={`err-${idx}`}>
                        {err.row > 0 ? `第 ${err.row} 行 · ${err.column}：${err.message}` : `${err.column}：${err.message}`}
                      </li>
                    ))}
                  </ul>
                }
              />
            )}

            {preview.items.length > 0 && (
              <Table<DefectImportPreviewItem>
                size="small"
                rowKey={(item) => item.excel_row}
                scroll={{ x: 860 }}
                pagination={{ pageSize: 10, hideOnSinglePage: true }}
                dataSource={preview.items}
                columns={[
                  { title: 'Excel 行', dataIndex: 'excel_row', width: 84, render: (v: number) => `第 ${v} 行` },
                  {
                    title: '操作',
                    dataIndex: 'valid',
                    width: 84,
                    render: (valid: boolean) => (valid ? <Tag color="green">新建</Tag> : <Tag color="red">有误</Tag>),
                  },
                  { title: '标题', dataIndex: 'title', width: 220, ellipsis: true },
                  {
                    title: '划分',
                    dataIndex: 'category',
                    width: 84,
                    render: (v: DefectImportPreviewItem['category']) => (
                      v ? <Tag color={CATEGORY_COLOR[v]}>{v}</Tag> : <Tag>未划分</Tag>
                    ),
                  },
                  {
                    title: '严重度',
                    dataIndex: 'severity',
                    width: 78,
                    render: (v: number) => <Tag color={SEVERITY_COLOR[v as 1 | 2 | 3 | 4]}>{SEVERITY_TEXT[v] ?? v}</Tag>,
                  },
                  {
                    title: '优先级',
                    dataIndex: 'priority',
                    width: 78,
                    render: (v: number) => (
                      <Tag color={PRIORITY_COLOR[v as 1 | 2 | 3 | 4]}>{PRIORITY_LABELS[v as 1 | 2 | 3 | 4] ?? v}</Tag>
                    ),
                  },
                  { title: '环境 / 版本', key: 'env', width: 140, render: (_, row) => [row.environment, row.affected_version].filter(Boolean).join(' / ') || '-' },
                  {
                    title: '接口信息',
                    key: 'api',
                    width: 160,
                    ellipsis: true,
                    render: (_, row) => (row.api_method || row.api_url ? `${row.api_method ?? ''} ${row.api_url ?? ''}`.trim() : '-'),
                  },
                ]}
              />
            )}
          </Space>
        )}
      </Space>
    </Modal>
  );
}
