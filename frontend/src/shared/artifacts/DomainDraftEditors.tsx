/**
 * 从统一产物注册表复用的领域草稿编辑器。
 * JSON 仍作为高级回退，不把不支持的语义静默改成另一种类型。
 */
import { Card, Form, Input, InputNumber, Select, Space, Typography } from 'antd';

interface DraftItem {
  item_id?: string;
  title?: string;
  name?: string;
  method?: string;
  path?: string;
  path_pattern?: string;
  locator?: string;
  action?: string;
  wait?: string;
  assertion?: string;
  response_status?: number;
  description?: string;
  [key: string]: unknown;
}

interface DomainDraftEditorProps {
  artifactType: string;
  content: Record<string, unknown>;
  items: DraftItem[];
  readOnly?: boolean;
  lockedItemIds?: string[];
  onChange?: (next: Record<string, unknown>) => void;
}

const DOMAIN_TYPES = new Set(['api_definition', 'api_request', 'scenario_flow', 'web_step', 'mock_rule', 'data_template']);

export function supportsDomainEditor(artifactType: string): boolean {
  return DOMAIN_TYPES.has(artifactType);
}

export function committedItemIds(refs: Record<string, unknown> | undefined): string[] {
  return Object.keys(refs ?? {}).flatMap((key) => {
    const index = key.lastIndexOf(':item:');
    return index >= 0 ? [key.slice(index + 6)] : [];
  });
}

export function DomainDraftEditor({ artifactType, content, items, readOnly = false, lockedItemIds = [], onChange }: DomainDraftEditorProps) {
  const locked = new Set(lockedItemIds);
  const update = (index: number, patch: DraftItem) => {
    onChange?.({ ...content, items: items.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item) });
  };

  return (
    <Space direction="vertical" className="atp-full-width">
      {items.map((item, index) => {
        const id = String(item.item_id ?? index);
        const disabled = readOnly || locked.has(id);
        return (
          <Card key={id} size="small" title={<Space>{item.title || item.name || id}{disabled && item.item_id ? <Typography.Text type="secondary">已入库锁定</Typography.Text> : null}</Space>}>
            <Form layout="vertical" size="small" disabled={disabled}>
              <DraftFields artifactType={artifactType} item={item} onPatch={(patch) => update(index, patch)} />
            </Form>
          </Card>
        );
      })}
    </Space>
  );
}

function DraftFields({ artifactType, item, onPatch }: { artifactType: string; item: DraftItem; onPatch: (patch: DraftItem) => void }) {
  if (artifactType === 'api_definition' || artifactType === 'api_request') {
    return (
      <>
        <Field label="方法" value={item.method ?? 'GET'} onChange={(method) => onPatch({ method })} />
        <Field label="路径" value={item.path ?? ''} onChange={(path) => onPatch({ path })} />
        <Field label="说明" value={item.description ?? ''} onChange={(description) => onPatch({ description })} />
      </>
    );
  }
  if (artifactType === 'web_step') {
    return (
      <>
        <Field label="定位器" value={item.locator ?? ''} onChange={(locator) => onPatch({ locator })} />
        <Field label="动作" value={item.action ?? ''} onChange={(action) => onPatch({ action })} />
        <Field label="等待" value={item.wait ?? ''} onChange={(wait) => onPatch({ wait })} />
        <Field label="断言" value={item.assertion ?? ''} onChange={(assertion) => onPatch({ assertion })} />
      </>
    );
  }
  if (artifactType === 'mock_rule') {
    return (
      <>
        <Field label="方法" value={item.method ?? 'GET'} onChange={(method) => onPatch({ method })} />
        <Field label="匹配路径" value={item.path_pattern ?? ''} onChange={(path_pattern) => onPatch({ path_pattern })} />
        <Form.Item label="响应状态">
          <InputNumber min={100} max={599} value={item.response_status ?? 200} onChange={(response_status) => onPatch({ response_status: response_status ?? 200 })} />
        </Form.Item>
      </>
    );
  }
  if (artifactType === 'data_template') {
    return (
      <>
        <Field label="名称" value={item.name ?? ''} onChange={(name) => onPatch({ name })} />
        <Field label="说明" value={item.description ?? ''} onChange={(description) => onPatch({ description })} />
      </>
    );
  }
  const steps = JSON.stringify(item.steps ?? [], null, 2);
  return (
    <>
      <Field label="名称" value={item.name ?? item.title ?? ''} onChange={(name) => onPatch({ name })} />
      <Form.Item label="步骤" extra="需要是步骤数组。无法识别的场景语义会保留为待修正文本。">
        <Input.TextArea
          value={steps}
          autoSize={{ minRows: 3, maxRows: 8 }}
          onChange={(event) => {
            try {
              const parsed = JSON.parse(event.target.value) as unknown;
              if (Array.isArray(parsed)) onPatch({ steps: parsed });
            } catch {
              onPatch({ steps_text: event.target.value });
            }
          }}
        />
      </Form.Item>
      <Select
        aria-label="场景校验"
        value={Array.isArray(item.steps) ? 'valid' : 'invalid'}
        options={[{ value: 'valid', label: '步骤结构可校验' }, { value: 'invalid', label: '步骤结构不可用' }]}
        disabled
      />
    </>
  );
}

function Field({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <Form.Item label={label}>
      <Input value={value} onChange={(event) => onChange(event.target.value)} />
    </Form.Item>
  );
}
