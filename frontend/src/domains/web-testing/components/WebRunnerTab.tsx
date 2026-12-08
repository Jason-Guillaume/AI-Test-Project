/**
 * Web UI 受控步骤调试执行标签页组件：集成运行态横幅、步骤编辑器、执行触发与未保存提示。
 */
import { PlayCircleOutlined } from '@ant-design/icons';
import { Button, Form, Input, Select, Space } from 'antd';
import { WebRuntimeBanner } from './WebRuntimeBanner';
import { WebStepsEditor } from './WebStepsEditor';
import type { WebAuthProfileOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';

export interface WebRunnerFormValues {
  name: string;
  start_url: string;
  auth_profile_id?: number;
  browser: 'chromium' | 'firefox' | 'webkit';
}

export function WebRunnerTab({
  projectId,
  authProfiles,
  stepsJson,
  isStepsDirty,
  execResult,
  isExecuting,
  onStepsChange,
  onResetSteps,
  onExecute,
}: {
  projectId: number;
  authProfiles: WebAuthProfileOut[];
  stepsJson: string;
  isStepsDirty: boolean;
  execResult: string;
  isExecuting: boolean;
  onStepsChange: (next: string) => void;
  onResetSteps: () => void;
  onExecute: (values: WebRunnerFormValues) => void;
}) {
  const [execForm] = Form.useForm<WebRunnerFormValues>();

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <WebRuntimeBanner projectId={projectId} isExecuting={isExecuting} />
      <Form form={execForm} layout="inline" onFinish={onExecute}>
        <Form.Item name="name" initialValue="冒烟巡检" rules={[{ required: true, message: '请输入任务名称' }]}>
          <Input placeholder="任务名称" style={{ width: 160 }} />
        </Form.Item>
        <Form.Item name="start_url" rules={[{ required: true, message: '请输入授权目标 URL' }]}>
          <Input placeholder="https://target.example.com/login" style={{ width: 260 }} />
        </Form.Item>
        <Form.Item name="auth_profile_id">
          <Select allowClear placeholder="可选：认证态" style={{ width: 150 }} options={authProfiles.map((a) => ({ value: a.id, label: a.name }))} />
        </Form.Item>
        <Form.Item name="browser" initialValue="chromium">
          <Select aria-label="浏览器" options={['chromium', 'firefox', 'webkit'].map((value) => ({ value, label: value }))} />
        </Form.Item>
        <Space size={8}>
          <Button type="primary" htmlType="submit" icon={<PlayCircleOutlined />} loading={isExecuting}>
            触发执行
          </Button>
          {isStepsDirty ? <Button onClick={onResetSteps}>重置修改</Button> : null}
        </Space>
      </Form>
      <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
        <WebStepsEditor value={stepsJson} onChange={onStepsChange} />
        <CodeEditor title="执行结果" language="json" readOnly height={220} value={execResult || '// 触发后展示 Playwright 执行摘要'} />
      </div>
    </Space>
  );
}
