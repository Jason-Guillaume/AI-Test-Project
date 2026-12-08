/**
 * 测试用例导入向导步骤 2：多工作表选择、逐表表头行与字段映射页签、默认套件/类型与冲突策略配置。
 */
import { Alert, Checkbox, Form, Radio, Select, Space, Typography } from 'antd';
import { TestCaseImportSheetMappingPanel } from '@/domains/test-management/components/TestCaseImportSheetMappingPanel';
import type { Schemas, TestSuiteOut } from '@/shared/api/types';

export interface TestCaseImportConfigStepProps {
  preview: Schemas['ImportPreviewOut'];
  suites: TestSuiteOut[];
  sheetNames: string[];
  onSheetNamesChange: (sheets: string[]) => void;
  draftHeaderRows: Record<string, number | undefined>;
  manualHeaderRows: Record<string, number>;
  onDraftHeaderRowChange: (sheetName: string, row?: number) => void;
  onApplyHeaderRow: (sheetName: string, row: number) => void;
  onResetHeaderRow: (sheetName: string) => void;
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
  sheetFieldMappings: Record<string, Record<string, string>>;
  onSheetMappingChange: (sheetName: string, header: string, target: string) => void;
  sheetsMissingTitle: string[];
  busy: boolean;
}

export function TestCaseImportConfigStep({
  preview,
  suites,
  sheetNames,
  onSheetNamesChange,
  draftHeaderRows,
  manualHeaderRows,
  onDraftHeaderRowChange,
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
  sheetFieldMappings,
  onSheetMappingChange,
  sheetsMissingTitle,
  busy,
}: TestCaseImportConfigStepProps) {
  const availableSheets = preview.available_sheets ?? [];
  const isPlainXlsx = preview.file_format === 'xlsx' && !preview.is_native_format;
  const showMapping = preview.file_format !== 'xmind' && !preview.is_native_format;
  const sheetPreviews = preview.sheet_previews ?? [];

  return (
    <Form layout="vertical">
      {preview.file_format === 'xlsx' && availableSheets.length > 1 && (
        <Form.Item label="选择工作表（可多选，支持每张工作表独立表头行与字段映射）" style={{ marginBottom: 12 }}>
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
      {showMapping && sheetsMissingTitle.length > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={`工作表「${sheetsMissingTitle.join('、')}」尚未映射「用例标题 (title)」列，请切换对应页签调整表头行或手动指定映射`}
        />
      )}
      {showMapping && sheetPreviews.length > 0 && (
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            支持将多个列映射到同一目标字段（例如同时将「接口名称」和「测试点」映射为用例标题，将按列顺序自动用 - 拼接）。
          </Typography.Text>
          <TestCaseImportSheetMappingPanel
            sheetPreviews={sheetPreviews}
            isPlainXlsx={isPlainXlsx}
            draftHeaderRows={draftHeaderRows}
            manualHeaderRows={manualHeaderRows}
            sheetFieldMappings={sheetFieldMappings}
            busy={busy}
            onDraftHeaderRowChange={onDraftHeaderRowChange}
            onApplyHeaderRow={onApplyHeaderRow}
            onResetHeaderRow={onResetHeaderRow}
            onSheetMappingChange={onSheetMappingChange}
          />
        </Space>
      )}
    </Form>
  );
}
