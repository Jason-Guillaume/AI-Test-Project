/**
 * 接口导入向导步骤 1（文件拖拽/文本粘贴）与步骤 2（目录/标签/冲突策略）配置表单。
 */
import { Form, Input, Radio, Select, Space, Tabs } from 'antd';
import type { ApiCollectionOut } from '@/shared/api/types';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';

export type ApiSourceFormat = 'openapi' | 'postman' | 'curl' | 'bruno';

export function detectApiFormat(filename: string, content: string): ApiSourceFormat {
  const lower = filename.toLowerCase();
  if (lower.endsWith('.bru')) return 'bruno';
  if (lower.endsWith('.curl') || content.trim().toLowerCase().startsWith('curl ')) return 'curl';
  if (lower.endsWith('.yaml') || lower.endsWith('.yml')) return 'openapi';
  try {
    const parsed = JSON.parse(content) as Record<string, unknown>;
    if (
      parsed &&
      typeof parsed === 'object' &&
      ('item' in parsed || 'info' in parsed) &&
      !('openapi' in parsed) &&
      !('swagger' in parsed)
    ) {
      return 'postman';
    }
  } catch {
    // 非 JSON 则按 OpenAPI YAML/文本处理
  }
  return 'openapi';
}

export function ApiImportSourceStep({
  inputMode,
  onInputModeChange,
  format,
  onFormatChange,
  files,
  onAddFiles,
  onRemoveFile,
  pasteText,
  onPasteTextChange,
}: {
  inputMode: 'file' | 'paste';
  onInputModeChange: (mode: 'file' | 'paste') => void;
  format: ApiSourceFormat;
  onFormatChange: (fmt: ApiSourceFormat) => void;
  files: QueuedFileItem[];
  onAddFiles: (added: File[]) => void;
  onRemoveFile: (uid: string) => void;
  pasteText: string;
  onPasteTextChange: (val: string) => void;
}) {
  return (
    <Tabs
      activeKey={inputMode}
      onChange={(key) => onInputModeChange(key as 'file' | 'paste')}
      items={[
        {
          key: 'file',
          label: '文件拖拽 / 选择',
          children: (
            <FileDropQueue
              accept=".json,.yaml,.yml,.bru,.txt,.curl"
              multiple
              maxSizeBytes={5 * 1024 * 1024}
              title="点击选择或将接口文档拖拽到此区域"
              hint="支持 OpenAPI 3.x / Swagger 2.0 (JSON/YAML)、Postman Collection (JSON)、Bruno (.bru/.json)、cURL 文本（自动识别格式）"
              items={files}
              onAddFiles={onAddFiles}
              onRemove={onRemoveFile}
            />
          ),
        },
        {
          key: 'paste',
          label: '文本粘贴',
          children: (
            <Form layout="vertical">
              <Form.Item label="来源格式">
                <Select
                  value={format}
                  onChange={onFormatChange}
                  options={[
                    { value: 'openapi', label: 'OpenAPI 3.x / Swagger 2.0 (JSON/YAML)' },
                    { value: 'postman', label: 'Postman Collection (JSON)' },
                    { value: 'curl', label: 'cURL 命令文本' },
                    { value: 'bruno', label: 'Bruno (.bru / JSON)' },
                  ]}
                />
              </Form.Item>
              <Form.Item label="接口定义内容">
                <Input.TextArea
                  rows={8}
                  value={pasteText}
                  onChange={(e) => onPasteTextChange(e.target.value)}
                  placeholder="粘贴 OpenAPI JSON/YAML、Postman 集合、Bruno DSL 或 cURL 命令"
                />
              </Form.Item>
            </Form>
          ),
        },
      ]}
    />
  );
}

export function ApiImportPolicyStep({
  collections,
  collectionId,
  onCollectionChange,
  extraTags,
  onExtraTagsChange,
  conflictStrategy,
  onConflictStrategyChange,
}: {
  collections: ApiCollectionOut[];
  collectionId?: number;
  onCollectionChange: (id?: number) => void;
  extraTags: string[];
  onExtraTagsChange: (tags: string[]) => void;
  conflictStrategy: 'skip' | 'overwrite';
  onConflictStrategyChange: (strategy: 'skip' | 'overwrite') => void;
}) {
  return (
    <Form layout="vertical">
      <Form.Item label="目标接口目录（留空导入至项目根目录）">
        <Select
          allowClear
          placeholder="选择目标目录"
          value={collectionId}
          onChange={onCollectionChange}
          options={collections.map((c) => ({ value: c.id, label: c.name }))}
        />
      </Form.Item>
      <Form.Item label="附加标签（可选）">
        <Select mode="tags" value={extraTags} onChange={onExtraTagsChange} placeholder="输入标签后回车" />
      </Form.Item>
      <Form.Item label="同名同路径冲突策略">
        <Radio.Group value={conflictStrategy} onChange={(e) => onConflictStrategyChange(e.target.value)}>
          <Space direction="vertical">
            <Radio value="skip">跳过既有接口（安全默认，避免误覆盖）</Radio>
            <Radio value="overwrite">覆盖更新既有接口（仅更新有变更项并递增版本号）</Radio>
          </Space>
        </Radio.Group>
      </Form.Item>
    </Form>
  );
}
