/**
 * 数据模板实时预览抽屉组件（调用 POST /data-templates/{id}/preview）。
 */
import { EyeOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { App, Button, Drawer, InputNumber, Select, Space, Table, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { dataFactoryApi, type DataTemplatePreviewOut } from '../api/dataFactoryApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { DataTemplateOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { LoadingState } from '@/shared/components/StateViews';
import { safeJsonStringify } from '@/shared/lib/formatters';

export function DataTemplatePreviewDrawer({
  projectId,
  template,
  onClose,
}: {
  projectId: number;
  template: DataTemplateOut | null;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [count, setCount] = useState(3);
  const [mode, setMode] = useState<'normal' | 'boundary' | 'abnormal'>('normal');
  const [seed, setSeed] = useState<number | undefined>();
  const [preview, setPreview] = useState<DataTemplatePreviewOut | null>(null);

  const previewMutation = useMutation({
    mutationFn: (tplId: number) =>
      dataFactoryApi.previewTemplate(projectId, tplId, { count, mode, seed: seed ?? null }),
    onSuccess: (res) => setPreview(res),
    onError: (err) => message.error(getErrorMessage(err, '模板预览失败')),
  });

  useEffect(() => {
    if (template) {
      setPreview(null);
      previewMutation.mutate(template.id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [template?.id]);

  return (
    <Drawer
      title={`数据模板预览 · ${template?.name ?? ''}`}
      open={Boolean(template)}
      onClose={onClose}
      width="min(760px, 100vw)"
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={14}>
        <Space wrap>
          <InputNumber
            size="small"
            min={1}
            max={20}
            precision={0}
            addonBefore="样例数"
            style={{ width: 140 }}
            value={count}
            onChange={(v) => setCount(v ?? 3)}
          />
          <Select
            size="small"
            style={{ width: 130 }}
            value={mode}
            onChange={setMode}
            options={[
              { value: 'normal', label: '常规模式' },
              { value: 'boundary', label: '边界模式' },
              { value: 'abnormal', label: '异常模式' },
            ]}
          />
          <InputNumber
            size="small"
            precision={0}
            placeholder="随机种子(可选)"
            style={{ width: 140 }}
            value={seed}
            onChange={(v) => setSeed(v ?? undefined)}
          />
          <Button
            size="small"
            type="primary"
            icon={<EyeOutlined />}
            loading={previewMutation.isPending}
            onClick={() => template && previewMutation.mutate(template.id)}
          >
            重新预览
          </Button>
        </Space>

        {previewMutation.isPending && !preview ? (
          <LoadingState tip="正在生成模板样例数据..." />
        ) : preview ? (
          <Space direction="vertical" className="atp-full-width" size={12}>
            <Table
              size="small"
              rowKey="field"
              pagination={false}
              dataSource={preview.field_rules ?? []}
              columns={[
                { title: '字段名', dataIndex: 'field', width: 160 },
                { title: '规则类型', dataIndex: 'rule_type', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                { title: '规则配置', dataIndex: 'rule', ellipsis: true, render: (v: unknown) => safeJsonStringify(v, 0) },
              ]}
            />
            <CodeEditor
              title={`预览样例 (${preview.count} 条 · ${preview.mode})`}
              language="json"
              readOnly
              height={300}
              value={safeJsonStringify(preview.samples ?? [])}
            />
          </Space>
        ) : null}
      </Space>
    </Drawer>
  );
}
