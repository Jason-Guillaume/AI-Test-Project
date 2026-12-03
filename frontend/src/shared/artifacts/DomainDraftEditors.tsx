/**
 * 实用领域草稿编辑器（替代原始 JSON 文本框）：
 * - 覆盖接口定义/请求、业务场景（React Flow 拓扑 + 步骤行）、Web UI 步骤、Mock 规则、数据模板、缺陷与报告；
 * - 已入库条目默认锁定（已入库锁定），需显式点击「提出更新提案」才解锁编辑，防止静默重复写入。
 */
import { DeleteOutlined, EditOutlined, LockOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Card, Form, Input, InputNumber, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { ScenarioDraftEditor, type ScenarioStep } from './ScenarioDraftEditor';

interface DraftItem {
  item_id?: string;
  title?: string;
  name?: string;
  method?: string;
  path?: string;
  url?: string;
  auth_ref?: string;
  path_pattern?: string;
  locator?: string;
  action?: string;
  value?: string;
  wait?: string;
  assertion?: string;
  response_status?: number;
  response_body?: Record<string, unknown>;
  assertions?: Array<Record<string, unknown>>;
  fields?: Array<Record<string, unknown>>;
  steps?: ScenarioStep[];
  severity?: string;
  priority?: string;
  reproduction_steps?: string;
  evidence_links?: string[];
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

const DOMAIN_TYPES = new Set([
  'api_definition', 'api_request', 'scenario_flow', 'web_step', 'mock_rule', 'data_template', 'defect', 'report',
]);
const HTTP_METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }));
const WEB_ACTIONS = ['goto', 'click', 'fill', 'select', 'wait', 'assert'].map((a) => ({ value: a, label: a }));

export function supportsDomainEditor(artifactType: string): boolean {
  return DOMAIN_TYPES.has(artifactType);
}

export function committedItemIds(refs: Record<string, unknown> | undefined): string[] {
  return Object.keys(refs ?? {}).flatMap((key) => {
    const index = key.lastIndexOf(':item:');
    return index >= 0 ? [key.slice(index + 6)] : [];
  });
}

export function DomainDraftEditor({
  artifactType, content, items, readOnly = false, lockedItemIds = [], onChange,
}: DomainDraftEditorProps) {
  const [unlockedProposals, setUnlockedProposals] = useState<Record<string, boolean>>({});
  const lockedSet = new Set(lockedItemIds);

  const update = (index: number, patch: DraftItem) => {
    onChange?.({
      ...content,
      items: items.map((item, idx) => (idx === index ? { ...item, ...patch } : item)),
    });
  };

  return (
    <Space direction="vertical" size={10} className="atp-full-width">
      {items.map((item, index) => {
        const id = String(item.item_id ?? index);
        const isCommitted = lockedSet.has(id);
        const isProposalMode = Boolean(unlockedProposals[id]);
        const disabled = readOnly || (isCommitted && !isProposalMode);
        return (
          <Card
            key={id}
            size="small"
            title={(
              <Space wrap size={6}>
                <Typography.Text strong>{item.title || item.name || id}</Typography.Text>
                {isCommitted && !isProposalMode ? <Tag icon={<LockOutlined />} color="default">已入库锁定</Tag> : null}
                {isCommitted && isProposalMode ? <Tag color="gold">更新提案中</Tag> : null}
              </Space>
            )}
            extra={isCommitted && !readOnly && !isProposalMode ? (
              <Button
                size="small"
                icon={<EditOutlined />}
                onClick={() => {
                  setUnlockedProposals((p) => ({ ...p, [id]: true }));
                  update(index, { explicit_update: true });
                }}
              >
                提出更新提案
              </Button>
            ) : null}
          >
            <Form layout="vertical" size="small" disabled={disabled}>
              <DraftFields artifactType={artifactType} item={item} disabled={disabled} onPatch={(patch) => update(index, patch)} />
            </Form>
          </Card>
        );
      })}
    </Space>
  );
}

function DraftFields({
  artifactType, item, disabled, onPatch,
}: { artifactType: string; item: DraftItem; disabled: boolean; onPatch: (patch: DraftItem) => void }) {
  if (artifactType === 'api_definition' || artifactType === 'api_request') {
    const assertions = Array.isArray(item.assertions) ? item.assertions : [];
    return (
      <>
        <Space wrap size={8} className="atp-full-width">
          <Form.Item label="方法" style={{ width: 110, marginBottom: 8 }}>
            <Select value={item.method ?? 'GET'} options={HTTP_METHODS} onChange={(method) => onPatch({ method })} />
          </Form.Item>
          <Form.Item label="URL / 路径" style={{ flex: 1, minWidth: 220, marginBottom: 8 }}>
            <Input value={item.path ?? item.url ?? ''} onChange={(e) => onPatch({ path: e.target.value })} />
          </Form.Item>
          <Form.Item label="鉴权引用" style={{ width: 160, marginBottom: 8 }}>
            <Input placeholder="如 Bearer / 凭据名" value={item.auth_ref ?? ''} onChange={(e) => onPatch({ auth_ref: e.target.value })} />
          </Form.Item>
        </Space>
        <Field label="接口说明与参数摘要" value={item.description ?? ''} onChange={(description) => onPatch({ description })} />
        <Form.Item label="响应断言">
          <Space direction="vertical" size={6} className="atp-full-width">
            {assertions.map((a, idx) => (
              <Space key={idx} wrap>
                <Input size="small" style={{ width: 120 }} placeholder="字段/状态码" value={String(a.type ?? a.field ?? '')}
                  onChange={(e) => onPatch({ assertions: assertions.map((x, i) => (i === idx ? { ...x, type: e.target.value } : x)) })} />
                <Input size="small" style={{ width: 180 }} placeholder="预期值" value={String(a.expected ?? '')}
                  onChange={(e) => onPatch({ assertions: assertions.map((x, i) => (i === idx ? { ...x, expected: e.target.value } : x)) })} />
                {!disabled ? (
                  <Button size="small" type="text" danger icon={<DeleteOutlined />}
                    onClick={() => onPatch({ assertions: assertions.filter((_, i) => i !== idx) })} />
                ) : null}
              </Space>
            ))}
            {!disabled ? (
              <Button size="small" icon={<PlusOutlined />}
                onClick={() => onPatch({ assertions: [...assertions, { type: 'status_code', expected: '200' }] })}>
                新增断言
              </Button>
            ) : null}
          </Space>
        </Form.Item>
      </>
    );
  }

  if (artifactType === 'scenario_flow') {
    return (
      <ScenarioDraftEditor
        name={String(item.name ?? item.title ?? '')} steps={Array.isArray(item.steps) ? item.steps : []}
        disabled={disabled} onChangeName={(name) => onPatch({ name })} onChangeSteps={(steps) => onPatch({ steps })}
      />
    );
  }

  if (artifactType === 'web_step') {
    return (
      <Space wrap size={8} className="atp-full-width">
        <Form.Item label="动作" style={{ width: 120, marginBottom: 8 }}>
          <Select value={item.action ?? 'click'} options={WEB_ACTIONS} onChange={(action) => onPatch({ action })} />
        </Form.Item>
        <Form.Item label="元素定位器" style={{ flex: 1, minWidth: 180, marginBottom: 8 }}>
          <Input value={item.locator ?? ''} onChange={(e) => onPatch({ locator: e.target.value })} />
        </Form.Item>
        <Form.Item label="输入值 / 等待" style={{ width: 160, marginBottom: 8 }}>
          <Input value={item.value ?? item.wait ?? ''} onChange={(e) => onPatch({ value: e.target.value, wait: e.target.value })} />
        </Form.Item>
        <Form.Item label="预期断言" style={{ flex: 1, minWidth: 180, marginBottom: 8 }}>
          <Input value={item.assertion ?? ''} onChange={(e) => onPatch({ assertion: e.target.value })} />
        </Form.Item>
      </Space>
    );
  }

  if (artifactType === 'mock_rule') {
    return (
      <>
        <Space wrap size={8} className="atp-full-width">
          <Form.Item label="方法" style={{ width: 110, marginBottom: 8 }}><Select value={item.method ?? 'GET'} options={HTTP_METHODS} onChange={(method) => onPatch({ method })} /></Form.Item>
          <Form.Item label="匹配路径" style={{ flex: 1, minWidth: 200, marginBottom: 8 }}><Input value={item.path_pattern ?? ''} onChange={(e) => onPatch({ path_pattern: e.target.value })} /></Form.Item>
          <Form.Item label="状态码" style={{ width: 100, marginBottom: 8 }}><InputNumber min={100} max={599} value={item.response_status ?? 200} onChange={(response_status) => onPatch({ response_status: response_status ?? 200 })} /></Form.Item>
        </Space>
        <Field label="响应体说明与匹配条件" value={item.description ?? ''} onChange={(description) => onPatch({ description })} />
      </>
    );
  }

  if (artifactType === 'data_template') {
    const fields = Array.isArray(item.fields) ? item.fields : [];
    return (
      <>
        <Field label="模板名称" value={item.name ?? ''} onChange={(name) => onPatch({ name })} />
        <Field label="数据约束说明" value={item.description ?? ''} onChange={(description) => onPatch({ description })} />
        <Form.Item label="字段规则">
          <Space direction="vertical" size={6} className="atp-full-width">
            {fields.map((f, idx) => (
              <Space key={idx} wrap>
                <Input size="small" style={{ width: 130 }} placeholder="字段名" value={String(f.name ?? '')} onChange={(e) => onPatch({ fields: fields.map((x, i) => (i === idx ? { ...x, name: e.target.value } : x)) })} />
                <Input size="small" style={{ width: 110 }} placeholder="类型" value={String(f.type ?? 'string')} onChange={(e) => onPatch({ fields: fields.map((x, i) => (i === idx ? { ...x, type: e.target.value } : x)) })} />
                <Input size="small" style={{ width: 180 }} placeholder="约束/范围" value={String(f.constraint ?? '')} onChange={(e) => onPatch({ fields: fields.map((x, i) => (i === idx ? { ...x, constraint: e.target.value } : x)) })} />
              </Space>
            ))}
            {!disabled ? <Button size="small" icon={<PlusOutlined />} onClick={() => onPatch({ fields: [...fields, { name: '', type: 'string', constraint: '' }] })}>新增字段约束</Button> : null}
          </Space>
        </Form.Item>
      </>
    );
  }

  return (
    <>
      <Space wrap size={8}>
        <Form.Item label="严重级别" style={{ width: 120, marginBottom: 8 }}>
          <Select value={item.severity ?? 'medium'} onChange={(severity) => onPatch({ severity })} options={['critical', 'high', 'medium', 'low'].map((s) => ({ value: s, label: s }))} />
        </Form.Item>
        <Form.Item label="优先级" style={{ width: 100, marginBottom: 8 }}>
          <Select value={item.priority ?? 'P1'} onChange={(priority) => onPatch({ priority })} options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))} />
        </Form.Item>
      </Space>
      <Form.Item label="复现步骤 / 报告摘要">
        <Input.TextArea rows={3} value={String(item.reproduction_steps ?? item.description ?? '')} onChange={(e) => onPatch({ reproduction_steps: e.target.value, description: e.target.value })} />
      </Form.Item>
    </>
  );
}

function Field({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return (
    <Form.Item label={label} style={{ marginBottom: 8 }}>
      <Input value={value} onChange={(event) => onChange(event.target.value)} />
    </Form.Item>
  );
}
