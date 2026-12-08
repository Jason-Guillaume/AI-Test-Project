/**
 * 模型分项能力探针弹窗：支持选择连通性、流式输出、工具调用、结构化输出或全项探测，并结构化展示各分项实测结果。
 */
import { ApiOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Modal, Segmented, Space, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import {
  adminAiApi,
  type ModelProbeItemResult,
  type ModelProbeMode,
  type ModelProbeResponse,
} from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { ModelConfigOut } from '@/shared/api/types';

const PROBE_MODE_OPTIONS: Array<{ value: ModelProbeMode; label: string }> = [
  { value: 'connectivity', label: '连通性' },
  { value: 'streaming', label: '流式输出' },
  { value: 'tool_calling', label: '工具调用' },
  { value: 'structured_output', label: '结构化输出' },
  { value: 'all', label: '全项探测' },
];

const CAPABILITY_LABELS: Array<{ key: 'connectivity' | 'streaming' | 'tool_calling' | 'structured_output'; label: string }> = [
  { key: 'connectivity', label: '连通性 (/models)' },
  { key: 'streaming', label: '流式输出 (SSE)' },
  { key: 'tool_calling', label: '工具调用 (Tool Calling)' },
  { key: 'structured_output', label: '结构化输出 (JSON)' },
];

function renderCapabilityTag(item?: ModelProbeItemResult) {
  if (!item) return <Tag>未探测</Tag>;
  if (item.skipped) return <Tag color="default">本次跳过</Tag>;
  if (item.ok) return <Tag color="green">{item.verified === false ? '兼容声明' : '实测通过'}</Tag>;
  if (item.verified === false) return <Tag color="orange">未验证/不支持</Tag>;
  return <Tag color="red">探测失败</Tag>;
}

function readStoredItem(probe: Record<string, unknown>, key: string): ModelProbeItemResult | undefined {
  const val = probe[key];
  if (val && typeof val === 'object') return val as ModelProbeItemResult;
  return undefined;
}

export function ModelProbeModal({
  orgId,
  model,
  onClose,
  onProbed,
}: {
  orgId: number;
  model: ModelConfigOut | null;
  onClose: () => void;
  onProbed: () => void;
}) {
  const { message } = App.useApp();
  const [probeMode, setProbeMode] = useState<ModelProbeMode>('all');
  const [latestResult, setLatestResult] = useState<ModelProbeResponse | null>(null);

  useEffect(() => {
    if (model) {
      setProbeMode('all');
      setLatestResult(null);
    }
  }, [model]);

  const probeMutation = useMutation({
    mutationFn: () => adminAiApi.testModel(orgId, model!.id, probeMode),
    onSuccess: (res) => {
      setLatestResult(res);
      onProbed();
      if (res.ok) message.success(res.detail || '模型能力探针执行完成');
      else message.warning(res.detail || '模型能力探针存在异常项');
    },
    onError: (err) => message.error(getErrorMessage(err, '执行模型探针失败')),
  });

  const storedProbe = (model?.capability_probe_json ?? {}) as Record<string, unknown>;
  const activeCapabilities = {
    connectivity: latestResult?.connectivity ?? readStoredItem(storedProbe, 'connectivity'),
    streaming: latestResult?.streaming ?? readStoredItem(storedProbe, 'streaming'),
    tool_calling: latestResult?.tool_calling ?? readStoredItem(storedProbe, 'tool_calling'),
    structured_output: latestResult?.structured_output ?? readStoredItem(storedProbe, 'structured_output'),
  };

  return (
    <Modal
      title={
        <Space>
          <ApiOutlined />
          <span>分项能力探针 · {model?.name ?? ''}</span>
        </Space>
      }
      open={Boolean(model)}
      width={720}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>关闭</Button>
          <Button
            type="primary"
            icon={<ApiOutlined />}
            loading={probeMutation.isPending}
            onClick={() => probeMutation.mutate()}
          >
            执行探测
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      {model ? (
        <Space direction="vertical" className="atp-full-width" size={12}>
          <div>
            <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 6 }}>
              选择探测维度（可单独探测某项能力，或执行全项探针）：
            </Typography.Text>
            <Segmented
              block
              value={probeMode}
              onChange={(v) => setProbeMode(v as ModelProbeMode)}
              options={PROBE_MODE_OPTIONS}
            />
          </div>

          {model.provider === 'test_double' ? (
            <Alert type="warning" showIcon message="当前模型为受控测试桩 (test_double)，探针结果仅反映声明能力，不代表真实外部大模型。" />
          ) : null}

          {latestResult ? (
            <Alert
              type={latestResult.ok ? 'success' : 'error'}
              showIcon
              message={latestResult.detail || (latestResult.ok ? '探测通过' : '探测失败')}
              description={
                <Space wrap size={8}>
                  <Tag>模式：{latestResult.probe_mode}</Tag>
                  {typeof latestResult.latency_ms === 'number' ? <Tag>延迟：{Math.round(latestResult.latency_ms)} ms</Tag> : null}
                  {latestResult.protocol ? <Tag>协议：{latestResult.protocol}</Tag> : null}
                  {latestResult.error_category ? <Tag color="red">错误归类：{latestResult.error_category}</Tag> : null}
                  {typeof latestResult.dimension === 'number' ? <Tag color="purple">向量维度：{latestResult.dimension}</Tag> : null}
                </Space>
              }
            />
          ) : null}

          <Descriptions bordered size="small" column={1} title="各能力分项探针状态">
            {CAPABILITY_LABELS.map((cap) => {
              const item = activeCapabilities[cap.key];
              return (
                <Descriptions.Item key={cap.key} label={cap.label}>
                  <Space direction="vertical" size={2}>
                    <Space size={6} wrap>
                      {renderCapabilityTag(item)}
                      {item?.status_code ? <Tag>HTTP {item.status_code}</Tag> : null}
                      {item?.stream_protocol ? <Tag>{item.stream_protocol}</Tag> : null}
                      {item?.error_category ? <Tag color="red">{item.error_category}</Tag> : null}
                    </Space>
                    {item?.detail ? (
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.detail}</Typography.Text>
                    ) : null}
                  </Space>
                </Descriptions.Item>
              );
            })}
          </Descriptions>
        </Space>
      ) : null}
    </Modal>
  );
}
