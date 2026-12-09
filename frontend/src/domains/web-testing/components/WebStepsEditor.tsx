/**
 * Web UI 测试步骤可视化编辑器（对齐后端 WebStepSpec，支持页面对象定位器快速引用与 JSON 高级模式）。
 */
import { ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Input, Select, Space, Switch } from 'antd';
import { useMemo, useState } from 'react';
import type { WebPageObjectOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

const ACTIONS = [
  { value: 'navigate', label: '打开页面', field: 'value', input: '目标 URL（如 https://... 或 /login）' },
  { value: 'click', label: '点击元素', field: 'selector', input: '定位器或页面对象引用' },
  { value: 'fill', label: '填写输入', field: 'selector', input: '定位器或页面对象引用' },
  { value: 'press', label: '按键', field: 'selector', input: '定位器（可选）' },
  { value: 'hover', label: '悬停', field: 'selector', input: '定位器' },
  { value: 'wait_for', label: '等待元素', field: 'selector', input: '定位器' },
  { value: 'assert_visible', label: '断言可见', field: 'selector', input: '定位器' },
  { value: 'assert_text', label: '断言文本', field: 'selector', input: '定位器' },
  { value: 'assert_url', label: '断言 URL', field: 'expected', input: '预期 URL 片段' },
  { value: 'screenshot', label: '保存截图', field: 'value', input: '截图文件名（如 step1.png）' },
] as const;

export function WebStepsEditor({
  value,
  onChange,
  pageObjects = [],
}: {
  value: string;
  onChange: (next: string) => void;
  pageObjects?: WebPageObjectOut[];
}) {
  const [advanced, setAdvanced] = useState(false);
  const parsed = safeJsonParse<Record<string, unknown>[]>(value);
  const steps = parsed.ok && Array.isArray(parsed.data) && parsed.data.every((step) => step && typeof step === 'object')
    ? parsed.data
    : null;

  const locatorOptions = useMemo(() => {
    const opts: Array<{ label: string; value: string }> = [];
    for (const po of pageObjects) {
      const locs = (po.locators ?? {}) as Record<string, unknown>;
      for (const [key, val] of Object.entries(locs)) {
        const sel = typeof val === 'string' ? val : (typeof (val as Record<string, unknown>)?.value === 'string' ? String((val as Record<string, unknown>).value) : '');
        if (sel) opts.push({ label: `${po.name}.${key} (${sel})`, value: sel });
      }
    }
    return opts;
  }, [pageObjects]);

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
        <strong>测试步骤 ({steps?.length ?? 0})</strong>
        <Space>
          <span>高级 JSON</span>
          <Switch aria-label="高级编辑" checked={advanced || !steps} onChange={setAdvanced} disabled={!steps} />
        </Space>
      </div>
      {advanced || !steps ? (
        <CodeEditor title="步骤 JSON" value={value} onChange={onChange} height={240} />
      ) : (
        <>
          {steps.map((step, index) => {
            const action = ACTIONS.find((item) => item.value === step.action);
            const change = (patch: Record<string, unknown>) =>
              write(steps.map((item, i) => (i === index ? { ...item, ...patch } : item)));
            const fieldKey = action?.field ?? 'selector';
            const fieldVal = String(step[fieldKey] ?? step.locator ?? step.url ?? step.name ?? '');
            return (
              <div className="atp-step" key={index}>
                <Space wrap>
                  <Select
                    aria-label={`步骤 ${index + 1} 的动作`}
                    options={[
                      ...ACTIONS,
                      ...(!action && typeof step.action === 'string' ? [{ value: step.action, label: step.action }] : []),
                    ]}
                    value={String(step.action ?? '')}
                    onChange={(next) => change({ action: next })}
                    className="atp-step-action"
                  />
                  {fieldKey === 'selector' && locatorOptions.length > 0 ? (
                    <Select
                      allowClear
                      showSearch
                      size="small"
                      placeholder="快速选用页面对象定位器"
                      style={{ width: 220 }}
                      options={locatorOptions}
                      onChange={(sel) => { if (sel) change({ selector: sel }); }}
                    />
                  ) : null}
                  <Button type="text" disabled={index === 0} icon={<ArrowUpOutlined />} aria-label="上移步骤" onClick={() => move(index, -1)} />
                  <Button type="text" disabled={index === steps.length - 1} icon={<ArrowDownOutlined />} aria-label="下移步骤" onClick={() => move(index, 1)} />
                  <Button type="text" danger icon={<DeleteOutlined />} aria-label="移除步骤" onClick={() => write(steps.filter((_, i) => i !== index))} />
                </Space>
                {action && typeof step[fieldKey] !== 'object' ? (
                  <Input
                    placeholder={action.input}
                    aria-label={action.input}
                    value={fieldVal}
                    onChange={(event) => change({ [fieldKey]: event.target.value })}
                  />
                ) : null}
                {(step.action === 'fill' || step.action === 'press' || step.action === 'assert_text') ? (
                  <Input
                    placeholder={step.action === 'assert_text' ? '预期文本' : step.action === 'press' ? '按键（如 Enter）' : '输入内容（支持 {{变量}}）'}
                    value={String(step[step.action === 'assert_text' ? 'expected' : 'value'] ?? '')}
                    onChange={(event) => change({ [step.action === 'assert_text' ? 'expected' : 'value']: event.target.value })}
                  />
                ) : null}
              </div>
            );
          })}
          <Button icon={<PlusOutlined />} onClick={() => write([...steps, { action: 'click', selector: '' }])}>
            添加步骤
          </Button>
        </>
      )}
    </div>
  );
}
