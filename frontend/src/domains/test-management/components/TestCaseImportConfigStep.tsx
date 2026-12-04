/**
 * 测试用例导入向导步骤 2：工作表选择、默认套件、重复/部分成功策略与自定义列映射。
 */
import { Checkbox, Form, Radio, Select, Table } from 'antd';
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
];

export function TestCaseImportConfigStep({
  preview,
  suites,
  sheetName,
  onSheetChange,
  targetSuiteId,
  onTargetSuiteChange,
  duplicateStrategy,
  onDuplicateStrategyChange,
  partialSuccess,
  onPartialSuccessChange,
  mapping,
  onMappingChange,
}: {
  preview: Schemas['ImportPreviewOut'];
  suites: TestSuiteOut[];
  sheetName?: string;
  onSheetChange: (sheet: string) => void;
  targetSuiteId?: number;
  onTargetSuiteChange: (id?: number) => void;
  duplicateStrategy: 'skip' | 'overwrite' | 'create_new';
  onDuplicateStrategyChange: (strategy: 'skip' | 'overwrite' | 'create_new') => void;
  partialSuccess: boolean;
  onPartialSuccessChange: (checked: boolean) => void;
  mapping: Record<string, string>;
  onMappingChange: (header: string, target: string) => void;
}) {
  return (
    <Form layout="vertical">
      {preview.file_format === 'xlsx' && (preview.available_sheets?.length ?? 0) > 1 && (
        <Form.Item label="选择工作表（Sheet）">
          <Select
            value={sheetName}
            onChange={onSheetChange}
            options={(preview.available_sheets ?? []).map((name) => ({ value: name, label: name }))}
          />
        </Form.Item>
      )}
      <Form.Item label="默认归属测试套件（文件未指定套件路径时生效）">
        <Select
          allowClear
          value={targetSuiteId}
          onChange={onTargetSuiteChange}
          placeholder="不指定则归属项目根目录"
          options={suites.map((s) => ({ value: s.id, label: s.name }))}
        />
      </Form.Item>
      <Form.Item label="重复用例处理策略">
        <Radio.Group value={duplicateStrategy} onChange={(e) => onDuplicateStrategyChange(e.target.value)}>
          <Radio value="skip">跳过重复（安全默认）</Radio>
          <Radio value="overwrite">覆盖更新已有用例</Radio>
          <Radio value="create_new">保留并新建副本</Radio>
        </Radio.Group>
      </Form.Item>
      <Form.Item>
        <Checkbox checked={partialSuccess} onChange={(e) => onPartialSuccessChange(e.target.checked)}>
          允许部分成功（跳过异常行并导入合法行，完成后可下载失败行明细 CSV）
        </Checkbox>
      </Form.Item>
      {preview.file_format !== 'xmind' && !preview.is_native_format && (preview.detected_headers?.length ?? 0) > 0 && (
        <Table
          size="small"
          pagination={false}
          rowKey="header"
          dataSource={(preview.detected_headers ?? []).map((h) => ({ header: h }))}
          columns={[
            { title: '源表头列名', dataIndex: 'header', width: 220 },
            {
              title: '映射到目标字段',
              key: 'target',
              render: (_, row) => (
                <Select
                  style={{ width: 280 }}
                  size="small"
                  value={mapping[row.header] ?? ''}
                  onChange={(val) => onMappingChange(row.header, val)}
                  options={TARGET_FIELD_OPTIONS}
                />
              ),
            },
          ]}
        />
      )}
    </Form>
  );
}
