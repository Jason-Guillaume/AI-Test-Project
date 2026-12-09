/**
 * Web UI 受控步骤调试与资产执行标签页组件：
 * - 支持选择已持久化 Web UI 资产、项目运行环境（environment_id）、数据模板（test_data）与加密认证态；
 * - 支持将当前步骤保存/更新为持久化 UI 资产，执行结果进入统一执行证据体系（TestRun + Artifact）。
 */
import { PlayCircleOutlined, SaveOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Form, Input, Select, Space, Switch, Tag } from 'antd';
import { useEffect } from 'react';
import { webTestingApi, type WebUiAssetOut } from '../api/webTestingApi';
import { WebRuntimeBanner } from './WebRuntimeBanner';
import { WebStepsEditor } from './WebStepsEditor';
import { httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';

export interface WebRunnerFormValues {
  name: string;
  start_url: string;
  asset_id?: number;
  environment_id?: number;
  auth_profile_id?: number;
  data_template_id?: number;
  browser: 'chromium' | 'firefox' | 'webkit';
  record_trace?: boolean;
}

export function WebRunnerTab({
  projectId,
  selectedAsset,
  pageObjects,
  authProfiles,
  stepsJson,
  isStepsDirty,
  execResult,
  isExecuting,
  isSavingAsset,
  onSelectAsset,
  onStepsChange,
  onResetSteps,
  onSaveAsAsset,
  onExecute,
}: {
  projectId: number;
  selectedAsset: WebUiAssetOut | null;
  pageObjects: WebPageObjectOut[];
  authProfiles: WebAuthProfileOut[];
  stepsJson: string;
  isStepsDirty: boolean;
  execResult: string;
  isExecuting: boolean;
  isSavingAsset?: boolean;
  onSelectAsset: (asset: WebUiAssetOut | null) => void;
  onStepsChange: (next: string) => void;
  onResetSteps: () => void;
  onSaveAsAsset: (values: WebRunnerFormValues) => void;
  onExecute: (values: WebRunnerFormValues) => void;
}) {
  const [execForm] = Form.useForm<WebRunnerFormValues>();

  const assetsQuery = useQuery({
    queryKey: queryKeys.webTesting.assets(projectId, { page: 1, page_size: 100, include_archived: false }),
    queryFn: () => webTestingApi.listAssets(projectId, { page: 1, page_size: 100, include_archived: false }),
  });

  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => httpClient.get<Array<{ id: number; name: string; base_url?: string }>>(`/projects/${projectId}/environments`).then((r) => r.data),
  });

  const templatesQuery = useQuery({
    queryKey: queryKeys.dataFactory.templates(projectId),
    queryFn: () => httpClient.get<Array<{ id: number; name: string; schema_spec?: Record<string, unknown> }>>(`/projects/${projectId}/data-templates`).then((r) => r.data),
  });

  useEffect(() => {
    if (!selectedAsset) return;
    execForm.setFieldsValue({
      asset_id: selectedAsset.id,
      name: selectedAsset.name,
      start_url: selectedAsset.start_url || '',
      auth_profile_id: selectedAsset.auth_profile_id ?? undefined,
    });
  }, [execForm, selectedAsset]);

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <WebRuntimeBanner projectId={projectId} isExecuting={isExecuting} />
      {selectedAsset ? (
        <Space size={8} wrap>
          <Tag color="blue">当前加载资产：{selectedAsset.name} (v{selectedAsset.version})</Tag>
          <Button size="small" type="link" style={{ padding: 0 }} onClick={() => { onSelectAsset(null); execForm.setFieldValue('asset_id', undefined); }}>
            切换为临时调试
          </Button>
        </Space>
      ) : null}
      <Form form={execForm} layout="inline" onFinish={onExecute} style={{ rowGap: 8 }}>
        <Form.Item name="asset_id">
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="加载已保存 UI 资产"
            style={{ width: 200 }}
            options={(assetsQuery.data?.items ?? []).map((a) => ({ value: a.id, label: `${a.name} (v${a.version})` }))}
            onChange={(aid) => {
              const found = (assetsQuery.data?.items ?? []).find((a) => a.id === aid) ?? null;
              onSelectAsset(found);
            }}
          />
        </Form.Item>
        <Form.Item name="name" initialValue="冒烟巡检" rules={[{ required: true, message: '请输入任务名称' }]}>
          <Input placeholder="任务名称" style={{ width: 150 }} />
        </Form.Item>
        <Form.Item name="start_url" rules={[{ required: true, message: '请输入授权目标 URL' }]}>
          <Input placeholder="https://target.example.com/login" style={{ width: 240 }} />
        </Form.Item>
        <Form.Item name="environment_id">
          <Select
            allowClear
            placeholder="运行环境"
            style={{ width: 140 }}
            options={(envsQuery.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
          />
        </Form.Item>
        <Form.Item name="auth_profile_id">
          <Select allowClear placeholder="认证态" style={{ width: 130 }} options={authProfiles.map((a) => ({ value: a.id, label: a.name }))} />
        </Form.Item>
        <Form.Item name="data_template_id">
          <Select
            allowClear
            placeholder="数据模板"
            style={{ width: 140 }}
            options={(templatesQuery.data ?? []).map((t) => ({ value: t.id, label: t.name }))}
          />
        </Form.Item>
        <Form.Item name="browser" initialValue="chromium">
          <Select aria-label="浏览器" style={{ width: 110 }} options={['chromium', 'firefox', 'webkit'].map((value) => ({ value, label: value }))} />
        </Form.Item>
        <Form.Item name="record_trace" valuePropName="checked" initialValue={true} label="Trace">
          <Switch size="small" />
        </Form.Item>
        <Space size={6}>
          <Button type="primary" htmlType="submit" icon={<PlayCircleOutlined />} loading={isExecuting}>
            触发执行
          </Button>
          <Button icon={<SaveOutlined />} loading={isSavingAsset} onClick={() => onSaveAsAsset(execForm.getFieldsValue())}>
            {selectedAsset ? '保存更新资产' : '存为持久资产'}
          </Button>
          {isStepsDirty ? <Button onClick={onResetSteps}>重置修改</Button> : null}
        </Space>
      </Form>
      <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
        <WebStepsEditor value={stepsJson} onChange={onStepsChange} pageObjects={pageObjects} />
        <CodeEditor title="执行结果与证据摘要" language="json" readOnly height={240} value={execResult || '// 触发后展示 Playwright 执行结果、产物 ID 与统一证据摘要'} />
      </div>
    </Space>
  );
}
