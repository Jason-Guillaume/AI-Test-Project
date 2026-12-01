import { ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Input, Select, Space, Switch } from 'antd';
import { useState } from 'react';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

const actions = [
  { value: 'navigate', label: '打开页面', field: 'url', input: '页面地址' },
  { value: 'click', label: '点击', field: 'locator', input: '元素定位器' },
  { value: 'fill', label: '填写输入框', field: 'locator', input: '元素定位器' },
  { value: 'assert_visible', label: '检查元素可见', field: 'locator', input: '元素定位器' },
  { value: 'assert_text', label: '检查文本', field: 'locator', input: '元素定位器' },
  { value: 'screenshot', label: '截图', field: 'name', input: '截图名称' },
] as const;

export function WebStepsEditor({ value, onChange }: { value: string; onChange: (next: string) => void }) {
  const [advanced, setAdvanced] = useState(false);
  const parsed = safeJsonParse<Record<string, unknown>[]>(value);
  const steps = parsed.ok && Array.isArray(parsed.data) && parsed.data.every((step) => step && typeof step === 'object')
    ? parsed.data
    : null;

  const write = (next: Record<string, unknown>[]) => onChange(safeJsonStringify(next));
  const move = (index: number, offset: number) => {
    if (!steps) return;
    const next = [...steps];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    write(next);
  };

  return (
    <div className="atp-page-shell">
      <div className="atp-toolbar">
        <strong>测试步骤</strong>
        <Space><span>高级编辑</span><Switch aria-label="高级编辑" checked={advanced || !steps} onChange={setAdvanced} disabled={!steps} /></Space>
      </div>
      {advanced || !steps ? <CodeEditor title="步骤 JSON" value={value} onChange={onChange} /> : (
        <>
          {steps.map((step, index) => {
            const action = actions.find((item) => item.value === step.action);
            const change = (patch: Record<string, unknown>) => write(steps.map((item, i) => i === index ? { ...item, ...patch } : item));
            return (
              <div className="atp-step" key={index}>
                <Space wrap>
                  <Select
                    aria-label={`步骤 ${index + 1} 的动作`}
                    options={[...actions, ...(!action && typeof step.action === 'string' ? [{ value: step.action, label: step.action }] : [])]}
                    value={String(step.action ?? '')}
                    onChange={(next) => change({ action: next })}
                    className="atp-step-action"
                  />
                  <Button type="text" disabled={index === 0} icon={<ArrowUpOutlined />} aria-label="上移步骤" onClick={() => move(index, -1)} />
                  <Button type="text" disabled={index === steps.length - 1} icon={<ArrowDownOutlined />} aria-label="下移步骤" onClick={() => move(index, 1)} />
                  <Button type="text" danger icon={<DeleteOutlined />} aria-label="移除步骤" onClick={() => write(steps.filter((_, i) => i !== index))} />
                </Space>
                {action && (typeof step[action.field] !== 'object') && <Input
                  placeholder={action.input}
                  aria-label={action.input}
                  value={String(step[action.field] ?? '')}
                  onChange={(event) => change({ [action.field]: event.target.value })}
                />}
                {(step.action === 'fill' || step.action === 'assert_text') && <Input
                  placeholder={step.action === 'fill' ? '输入内容' : '预期文本'}
                  value={String(step[step.action === 'fill' ? 'value' : 'expected'] ?? '')}
                  onChange={(event) => change({ [step.action === 'fill' ? 'value' : 'expected']: event.target.value })}
                />}
              </div>
            );
          })}
          <Button icon={<PlusOutlined />} onClick={() => write([...steps, { action: 'click', locator: '' }])}>添加步骤</Button>
        </>
      )}
    </div>
  );
}
