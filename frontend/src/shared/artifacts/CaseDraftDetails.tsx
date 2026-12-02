import { Button, Form, Input, InputNumber, Space } from 'antd';
import { SortableStepsEditor } from '@/shared/components/SortableStepsEditor';

interface CaseDraftDetailsProps {
  item: Record<string, unknown>;
  onChange: (patch: Record<string, unknown>) => void;
}

const asRecords = (value: unknown): Array<Record<string, unknown>> =>
  Array.isArray(value) ? value.filter((item) => item !== null && typeof item === 'object') : [];

export function CaseDraftDetails({ item, onChange }: CaseDraftDetailsProps) {
  const steps = asRecords(item.steps).map((step, index) => ({
    uid: String(index),
    original: step,
    action: String(step.action ?? ''),
    expected: String(step.expected ?? ''),
    data_ref: String(step.data_ref ?? ''),
  }));
  const assertions = asRecords(item.assertions);
  const updateAssertion = (index: number, patch: Record<string, unknown>) =>
    onChange({ assertions: assertions.map((entry, position) => position === index ? { ...entry, ...patch } : entry) });
  return (
    <Form layout="vertical" size="small">
      <Form.Item label="前置条件">
        <Input.TextArea aria-label="前置条件" value={String(item.preconditions ?? '')} rows={2}
          onChange={(event) => onChange({ preconditions: event.target.value })} />
      </Form.Item>
      <Form.Item label="测试步骤">
        <SortableStepsEditor steps={steps} onChange={(next) => onChange({
          steps: next.map(({ original, action, expected, data_ref }, index) =>
            ({ ...original, step: index + 1, action, expected, data_ref })),
        })} />
      </Form.Item>
      <Form.Item label="断言">
        <Space direction="vertical" className="atp-full-width">
          {assertions.map((entry, index) => (
            <Space key={index} wrap>
              <Input aria-label={`断言类型 ${index + 1}`} value={String(entry.type ?? '')}
                onChange={(event) => updateAssertion(index, { type: event.target.value })} />
              {entry.type === 'status_code' ? (
                <InputNumber aria-label={`预期状态码 ${index + 1}`} value={typeof entry.expected === 'number' ? entry.expected : null}
                  min={100} max={599} onChange={(value) => updateAssertion(index, { expected: value })} />
              ) : (
                <Input aria-label={`断言预期 ${index + 1}`} value={String(entry.expected ?? '')}
                  onChange={(event) => updateAssertion(index, { expected: event.target.value })} />
              )}
              <Button type="text" danger onClick={() => onChange({ assertions: assertions.filter((_, pos) => pos !== index) })}>
                删除断言
              </Button>
            </Space>
          ))}
          <Button onClick={() => onChange({ assertions: [...assertions, { type: 'status_code', expected: null }] })}>
            新增断言
          </Button>
        </Space>
      </Form.Item>
    </Form>
  );
}
