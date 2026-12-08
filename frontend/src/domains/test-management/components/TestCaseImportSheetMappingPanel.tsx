/**
 * 多工作表导入映射子面板：按工作表页签展示独立的表头行号设置、首行示例值与目标字段映射（含便携接口列）。
 */
import { Alert, Button, InputNumber, Select, Space, Table, Tabs, Tag, Tooltip, Typography } from 'antd';
import type { Schemas } from '@/shared/api/types';

export const IMPORT_TARGET_FIELD_OPTIONS = [
  { value: '', label: '忽略此列' },
  { value: 'title', label: '用例标题 (title)' },
  { value: 'suite_path', label: '套件路径 (suite_path)' },
  { value: 'case_type', label: '用例类型 (case_type)' },
  { value: 'priority', label: '优先级 (priority)' },
  { value: 'category', label: '分类 (category)' },
  { value: 'preconditions', label: '前置条件 (preconditions)' },
  { value: 'steps', label: '测试步骤 (steps)' },
  { value: 'step_expected', label: '步骤预期 (step_expected)' },
  { value: 'expected_result', label: '整体预期结果 (expected_result)' },
  { value: 'tags', label: '标签 (tags)' },
  { value: 'external_id', label: '外部编号 (external_id)' },
  { value: 'requirement_key', label: '关联需求 (requirement_key)' },
  { value: 'test_point_title', label: '关联测试点 (test_point_title)' },
  { value: 'api_method', label: '接口方法 (api_method)' },
  { value: 'api_path', label: '接口路径 (api_path)' },
  { value: 'test_data_json', label: '测试数据 JSON (test_data_json)' },
];

interface SheetMappingBodyProps {
  sheet: Schemas['ImportSheetPreviewOut'];
  isPlainXlsx: boolean;
  draftHeaderRow?: number;
  isManualHeaderRow: boolean;
  mapping: Record<string, string>;
  busy: boolean;
  onDraftHeaderRowChange: (row?: number) => void;
  onApplyHeaderRow: (row: number) => void;
  onResetHeaderRow: () => void;
  onMappingChange: (header: string, target: string) => void;
}

function SheetMappingBody({
  sheet,
  isPlainXlsx,
  draftHeaderRow,
  isManualHeaderRow,
  mapping,
  busy,
  onDraftHeaderRowChange,
  onApplyHeaderRow,
  onResetHeaderRow,
  onMappingChange,
}: SheetMappingBodyProps) {
  const headers = sheet.headers ?? [];
  const samples = sheet.sample_values ?? {};
  const effectiveRow = draftHeaderRow ?? sheet.header_row ?? 1;
  const hasTitle = Object.values(mapping).includes('title');

  return (
    <Space direction="vertical" size={10} style={{ width: '100%' }}>
      {isPlainXlsx && (
        <Space wrap>
          <Typography.Text>表头所在行号（1-based）：</Typography.Text>
          <InputNumber
            min={1} max={50} precision={0} disabled={busy} value={effectiveRow}
            onChange={(val) => onDraftHeaderRowChange(typeof val === 'number' ? val : undefined)}
            onPressEnter={() => { if (!busy) onApplyHeaderRow(effectiveRow); }}
          />
          <Button size="small" loading={busy} onClick={() => onApplyHeaderRow(effectiveRow)}>
            重新读取本表表头
          </Button>
          {isManualHeaderRow && (
            <Button size="small" type="link" disabled={busy} onClick={onResetHeaderRow}>恢复自动探测</Button>
          )}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            当前生效第 {sheet.header_row ?? 1} 行 · 共 {sheet.total_rows} 行
          </Typography.Text>
        </Space>
      )}
      {!hasTitle && (
        <Alert
          type="warning"
          showIcon
          message={`工作表「${sheet.sheet_name || '默认'}」尚未指定「用例标题 (title)」映射，请调整表头行或手动指定映射`}
        />
      )}
      {headers.length > 0 && (
        <Table
          size="small"
          pagination={false}
          scroll={{ y: 240 }}
          rowKey="header"
          dataSource={headers.map((h) => ({ header: h, sample: samples[h] ?? '' }))}
          columns={[
            { title: '源表头列名', dataIndex: 'header', width: 180, ellipsis: true },
            {
              title: '首行示例值',
              dataIndex: 'sample',
              ellipsis: { showTitle: false },
              render: (val: string) =>
                val ? (
                  <Tooltip title={val}>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{val}</Typography.Text>
                  </Tooltip>
                ) : (
                  <Typography.Text type="secondary">-</Typography.Text>
                ),
            },
            {
              title: '映射到目标字段',
              key: 'target',
              width: 260,
              render: (_, row) => (
                <Select
                  style={{ width: 240 }}
                  size="small"
                  value={mapping[row.header] ?? ''}
                  onChange={(val) => onMappingChange(row.header, val)}
                  options={IMPORT_TARGET_FIELD_OPTIONS}
                />
              ),
            },
          ]}
        />
      )}
    </Space>
  );
}

interface TestCaseImportSheetMappingPanelProps {
  sheetPreviews: Schemas['ImportSheetPreviewOut'][];
  isPlainXlsx: boolean;
  draftHeaderRows: Record<string, number | undefined>;
  manualHeaderRows: Record<string, number>;
  sheetFieldMappings: Record<string, Record<string, string>>;
  busy: boolean;
  onDraftHeaderRowChange: (sheetName: string, row?: number) => void;
  onApplyHeaderRow: (sheetName: string, row: number) => void;
  onResetHeaderRow: (sheetName: string) => void;
  onSheetMappingChange: (sheetName: string, header: string, target: string) => void;
}

export function TestCaseImportSheetMappingPanel({
  sheetPreviews,
  isPlainXlsx,
  draftHeaderRows,
  manualHeaderRows,
  sheetFieldMappings,
  busy,
  onDraftHeaderRowChange,
  onApplyHeaderRow,
  onResetHeaderRow,
  onSheetMappingChange,
}: TestCaseImportSheetMappingPanelProps) {
  if (sheetPreviews.length === 0) return null;

  if (sheetPreviews.length === 1) {
    const sp = sheetPreviews[0];
    return (
      <SheetMappingBody
        sheet={sp}
        isPlainXlsx={isPlainXlsx}
        draftHeaderRow={draftHeaderRows[sp.sheet_name]}
        isManualHeaderRow={manualHeaderRows[sp.sheet_name] !== undefined}
        mapping={sheetFieldMappings[sp.sheet_name] ?? sp.applied_mapping ?? {}}
        busy={busy}
        onDraftHeaderRowChange={(row) => onDraftHeaderRowChange(sp.sheet_name, row)}
        onApplyHeaderRow={(row) => onApplyHeaderRow(sp.sheet_name, row)}
        onResetHeaderRow={() => onResetHeaderRow(sp.sheet_name)}
        onMappingChange={(h, target) => onSheetMappingChange(sp.sheet_name, h, target)}
      />
    );
  }

  return (
    <Tabs
      size="small"
      items={sheetPreviews.map((sp) => {
        const currentMapping = sheetFieldMappings[sp.sheet_name] ?? sp.applied_mapping ?? {};
        const hasTitle = Object.values(currentMapping).includes('title');
        return {
          key: sp.sheet_name,
          label: (
            <Space size={6}>
              <span>{sp.sheet_name}</span>
              <Tag color={hasTitle ? 'blue' : 'warning'} style={{ margin: 0 }}>
                {hasTitle ? `${sp.total_rows}行` : '缺标题'}
              </Tag>
            </Space>
          ),
          children: (
            <SheetMappingBody
              sheet={sp}
              isPlainXlsx={isPlainXlsx}
              draftHeaderRow={draftHeaderRows[sp.sheet_name]}
              isManualHeaderRow={manualHeaderRows[sp.sheet_name] !== undefined}
              mapping={currentMapping}
              busy={busy}
              onDraftHeaderRowChange={(row) => onDraftHeaderRowChange(sp.sheet_name, row)}
              onApplyHeaderRow={(row) => onApplyHeaderRow(sp.sheet_name, row)}
              onResetHeaderRow={() => onResetHeaderRow(sp.sheet_name)}
              onMappingChange={(h, target) => onSheetMappingChange(sp.sheet_name, h, target)}
            />
          ),
        };
      })}
    />
  );
}
