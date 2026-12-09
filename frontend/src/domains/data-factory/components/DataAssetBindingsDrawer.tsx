/**
 * 数据工厂资产关联抽屉：将数据模板或数据池绑定到业务测试用例或业务场景，支持查看与解绑。
 */
import { DeleteOutlined, LinkOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { dataFactoryApi, type DataAssetBindingOut } from '../api/dataFactoryApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { formatDateTime } from '@/shared/lib/formatters';

export interface BindingAssetTarget {
  kind: 'template' | 'pool';
  id: number;
  name: string;
}

export function DataAssetBindingsDrawer({
  projectId,
  asset,
  onClose,
}: {
  projectId: number;
  asset: BindingAssetTarget | null;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [targetType, setTargetType] = useState<'test_case' | 'business_scenario'>('test_case');
  const [targetId, setTargetId] = useState<number | undefined>(undefined);
  const [paramAlias, setParamAlias] = useState('');
  const [note, setNote] = useState('');

  const qk = ['project', projectId, 'data-factory', 'bindings', asset?.kind, asset?.id];

  const bindingsQuery = useQuery({
    queryKey: qk,
    queryFn: () => dataFactoryApi.listBindings(projectId, { asset_kind: asset!.kind, asset_id: asset!.id }),
    enabled: Boolean(asset),
  });

  const casesQuery = useQuery({
    queryKey: ['project', projectId, 'data-binding-cases'],
    queryFn: () =>
      httpClient
        .get<{ items: Array<{ id: number; case_code?: string; title: string }> }>(
          `/projects/${projectId}/test-cases`,
          { params: { page: 1, page_size: 100 } },
        )
        .then((r) => r.data.items ?? []),
    enabled: Boolean(asset) && targetType === 'test_case',
  });

  const scenariosQuery = useQuery({
    queryKey: ['project', projectId, 'data-binding-scenarios'],
    queryFn: () =>
      httpClient
        .get<Array<{ id: number; name: string }>>(`/projects/${projectId}/scenarios`)
        .then((r) => r.data),
    enabled: Boolean(asset) && targetType === 'business_scenario',
  });

  const createMutation = useMutation({
    mutationFn: () =>
      dataFactoryApi.createBinding(projectId, {
        asset_kind: asset!.kind,
        asset_id: asset!.id,
        target_type: targetType,
        target_id: targetId!,
        param_alias: paramAlias.trim(),
        note: note.trim(),
      }),
    onSuccess: () => {
      message.success('资产关联已保存');
      setTargetId(undefined);
      setParamAlias('');
      setNote('');
      void queryClient.invalidateQueries({ queryKey: qk });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteMutation = useMutation({
    mutationFn: (bindingId: number) => dataFactoryApi.deleteBinding(projectId, bindingId),
    onSuccess: () => {
      message.success('已解除资产关联');
      void queryClient.invalidateQueries({ queryKey: qk });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const targetOptions = targetType === 'test_case'
    ? (casesQuery.data ?? []).map((c) => ({ value: c.id, label: `${c.case_code ? `[${c.case_code}] ` : ''}${c.title} (#${c.id})` }))
    : (scenariosQuery.data ?? []).map((s) => ({ value: s.id, label: `${s.name} (#${s.id})` }));

  return (
    <Drawer
      title={asset ? `资产关联 · ${asset.kind === 'template' ? '数据模板' : '数据池'}「${asset.name}」` : '资产关联'}
      open={Boolean(asset)}
      onClose={onClose}
      width={680}
    >
      {asset ? (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Card size="small" title="新增业务资产关联">
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              <Space wrap>
                <Select
                  value={targetType}
                  onChange={(v) => { setTargetType(v); setTargetId(undefined); }}
                  style={{ width: 140 }}
                  options={[
                    { value: 'test_case', label: '业务测试用例' },
                    { value: 'business_scenario', label: '业务场景' },
                  ]}
                />
                <Select
                  showSearch
                  optionFilterProp="label"
                  placeholder="选择目标资产"
                  style={{ width: 320 }}
                  value={targetId}
                  onChange={setTargetId}
                  options={targetOptions}
                />
              </Space>
              <Space wrap>
                <Input placeholder="参数别名（可选，如 user_data）" style={{ width: 220 }} value={paramAlias} onChange={(e) => setParamAlias(e.target.value)} />
                <Input placeholder="说明备注（可选）" style={{ width: 220 }} value={note} onChange={(e) => setNote(e.target.value)} />
                <Button type="primary" icon={<LinkOutlined />} disabled={!targetId} loading={createMutation.isPending} onClick={() => createMutation.mutate()}>
                  绑定
                </Button>
              </Space>
            </Space>
          </Card>

          <Table<DataAssetBindingOut>
            size="small"
            rowKey="id"
            loading={bindingsQuery.isPending}
            dataSource={bindingsQuery.data ?? []}
            pagination={false}
            columns={[
              { title: '目标类型', dataIndex: 'target_type', width: 130, render: (v: string) => <Tag color="blue">{v === 'test_case' ? '测试用例' : '业务场景'}</Tag> },
              { title: '目标 ID', dataIndex: 'target_id', width: 90, render: (v: number) => `#${v}` },
              { title: '参数别名', dataIndex: 'param_alias', width: 120, render: (v: string) => v || '—' },
              { title: '备注', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '—' },
              { title: '创建时间', dataIndex: 'created_at', width: 150, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                width: 80,
                render: (_, r) => (
                  <Popconfirm title="确认解除绑定？" onConfirm={() => deleteMutation.mutate(r.id)}>
                    <Button size="small" type="link" danger icon={<DeleteOutlined />}>解绑</Button>
                  </Popconfirm>
                ),
              },
            ]}
          />
        </Space>
      ) : null}
    </Drawer>
  );
}
