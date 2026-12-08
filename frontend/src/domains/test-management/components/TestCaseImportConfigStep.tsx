/**
 * 测试用例导入向导步骤 2：多工作表选择、表头行微调、一级套件开关、策略与多列组合映射。
 */
import { Alert, Button, Checkbox, Form, InputNumber, Radio, Select, Space, Table, Tooltip, Typography } from 'antd';
import type { Schemas, TestSuiteOut } from '@/shared/api/types';

const TARGET_FIELD_OPTIONS = [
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
  { value: 'test_data_json', label: '测试数据 JSON (test_data_json)' },
];

export interface TestCaseImportConfigStepProps {
  preview: Schemas['ImportPreviewOut'];
  suites: TestSuiteOut[];
  sheetNames: string[];
  onSheetNamesChange: (sheets: string[]) => void;
  headerRow?: number;
  isManualHeaderRow?: boolean;
  onHeaderRowChange: (row?: number) => void;
  onApplyHeaderRow: (row: number) => void;
  onResetHeaderRow: () => void;
  useSheetAsSuite: boolean;
  onUseSheetAsSuiteChange: (checked: boolean) => void;
  targetSuiteId?: number;
  onTargetSuiteChange: (id?: number) => void;
  defaultCaseType: 'manual' | 'api' | 'web' | 'script' | 'scenario';
  onDefaultCaseTypeChange: (t: 'manual' | 'api' | 'web' | 'script' | 'scenario') => void;
  autoBindApi: boolean;
  onAutoBindApiChange: (checked: boolean) => void;
  duplicateStrategy: 'skip' | 'overwrite' | 'create_new';
  onDuplicateStrategyChange: (strategy: 'skip' | 'overwrite' | 'create_new') => void;
  partialSuccess: boolean;
  onPartialSuccessChange: (checked: boolean) => void;
  mapping: Record<string, string>;
  onMappingChange: (header: string, target: string) => void;
  hasTitleMapping: boolean;
  busy: boolean;
}

export function TestCaseImportConfigStep({
  preview,
  suites,
  sheetNames,
  onSheetNamesChange,
  headerRow,
  isManualHeaderRow,
  onHeaderRowChange,
  onApplyHeaderRow,
  onResetHeaderRow,
  useSheetAsSuite,
  onUseSheetAsSuiteChange,
  targetSuiteId,
  onTargetSuiteChange,
  defaultCaseType,
  onDefaultCaseTypeChange,
  autoBindApi,
  onAutoBindApiChange,
  duplicateStrategy,
  onDuplicateStrategyChange,
  partialSuccess,
  onPartialSuccessChange,
  mapping,
  onMappingChange,
  hasTitleMapping,
  busy,
}: TestCaseImportConfigStepProps) {
  const availableSheets = preview.available_sheets ?? [];
  const isPlainXlsx = preview.file_format === 'xlsx' && !preview.is_native_format;
  const showMapping = preview.file_format !== 'xmind' && !preview.is_native_format;
  const headers = preview.detected_headers ?? [];
  const samples = preview.sample_values ?? {};
  const effectiveRow = headerRow ?? preview.header_row ?? 1;

  return (
    <Form layout="vertical">
      {preview.file_format === 'xlsx' && availableSheets.length > 1 && (
        <Form.Item label="选择工作表（可多选合并导入）" style={{ marginBottom: 12 }}>
          <Select
            mode="multiple"
            allowClear
            disabled={busy}
            value={sheetNames}
            placeholder="请至少选择一个工作表"
            onChange={onSheetNamesChange}
            options={availableSheets.map((name) => ({ value: name, label: name }))}
          />
          {sheetNames.length > 1 && (
            <div style={{ marginTop: 8 }}>
              <Checkbox checked={useSheetAsSuite} onChange={(e) => onUseSheetAsSuiteChange(e.target.checked)}>
                将工作表名称作为一级套件目录前缀（按模块工作表自动建套件树）
              </Checkbox>
            </div>
          )}
        </Form.Item>
      )}
      {isPlainXlsx && (
        <Form.Item label="表头所在行号（1-based）" style={{ marginBottom: 12 }}>
          <Space wrap>
            <InputNumber
              min={1}
              max={50}
              precision={0}
              disabled={busy}
              value={effectiveRow}
              onChange={(val) => onHeaderRowChange(typeof val === 'number' ? val : undefined)}
              onPressEnter={() => {
                if (sheetNames.length > 0 && !busy) onApplyHeaderRow(effectiveRow);
              }}
            />
            <Button size="small" loading={busy} disabled={sheetNames.length === 0} onClick={() => onApplyHeaderRow(effectiveRow)}>
              重新读取表头
            </Button>
            {isManualHeaderRow && (
              <Button size="small" type="link" disabled={busy || sheetNames.length === 0} onClick={onResetHeaderRow}>
                恢复自动探测
              </Button>
            )}
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              当前生效第 {preview.header_row ?? 1} 行；若首行为横幅或填写说明，可修改后重新读取
            </Typography.Text>
          </Space>
        </Form.Item>
      )}
      <Form.Item label="默认归属测试套件（文件未指定套件路径时生效）" style={{ marginBottom: 12 }}>
        <Select
          allowClear
          value={targetSuiteId}
          onChange={onTargetSuiteChange}
          placeholder="不指定则归属项目根目录"
          options={suites.map((s) => ({ value: s.id, label: s.name }))}
        />
      </Form.Item>
      <Form.Item label="默认用例类型（文件未映射类型列时生效）" style={{ marginBottom: 12 }}>
        <Space wrap>
          <Select
            style={{ width: 180 }}
            value={defaultCaseType}
            onChange={onDefaultCaseTypeChange}
            options={[
              { value: 'manual', label: '手工用例 (manual)' },
              { value: 'api', label: '接口用例 (api)' },
              { value: 'web', label: 'Web UI 用例 (web)' },
              { value: 'script', label: '脚本用例 (script)' },
              { value: 'scenario', label: '业务场景 (scenario)' },
            ]}
          />
          <Checkbox checked={autoBindApi} onChange={(e) => onAutoBindApiChange(e.target.checked)}>
            自动按接口路径匹配并绑定项目接口目录
          </Checkbox>
        </Space>
      </Form.Item>
      <Form.Item label="重复用例处理策略" style={{ marginBottom: 12 }}>
        <Radio.Group value={duplicateStrategy} onChange={(e) => onDuplicateStrategyChange(e.target.value)}>
          <Radio value="skip">跳过重复（安全默认）</Radio>
          <Radio value="overwrite">覆盖更新已有用例</Radio>
          <Radio value="create_new">保留并新建副本</Radio>
        </Radio.Group>
      </Form.Item>
      <Form.Item style={{ marginBottom: 12 }}>
        <Checkbox checked={partialSuccess} onChange={(e) => onPartialSuccessChange(e.target.checked)}>
          允许部分成功（跳过异常行并导入合法行，完成后可下载失败行明细 CSV）
        </Checkbox>
      </Form.Item>
      {showMapping && !hasTitleMapping && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message="当前工作表未自动识别到「用例标题」列，请切换包含用例的工作表、调整表头行号，或在下表手动指定标题映射"
        />
      )}
      {showMapping && headers.length > 0 && (
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            支持将多个列映射到同一目标字段（例如同时将「接口名称」和「测试点」映射为用例标题，将按列顺序自动用 - 拼接）。
          </Typography.Text>
          <Table
            size="small"
            pagination={false}
            scroll={{ y: 280 }}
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
                    options={TARGET_FIELD_OPTIONS}
                  />
                ),
              },
            ]}
          />
        </Space>
      )}
    </Form>
  );
}
