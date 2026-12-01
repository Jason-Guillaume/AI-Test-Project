import { PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, List, Modal, Space, Tag } from 'antd';
import { useState } from 'react';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { Paginated, Schemas } from '@/shared/api/types';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';

type Requirement = Schemas['TestRequirementOut'];
type TestPoint = Schemas['TestPointOut'];

export function TestRequirementsPanel({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const prefix = `/projects/${projectId}`;
  const [page, setPage] = useState(1);
  const [selectedId, select] = useState<number>();
  const [mode, setMode] = useState<'requirement' | 'point'>();
  const [form] = Form.useForm<{ title: string; code?: string; description?: string }>();
  const requirementsKey = ['project', projectId, 'test-requirements'] as const;
  const requirements = useQuery({
    queryKey: [...requirementsKey, page],
    queryFn: () => httpClient.get<Paginated<Requirement>>(`${prefix}/test-requirements`, {
      params: { page, page_size: 10 },
    }).then((r) => r.data),
  });
  const active = requirements.data?.items.find((item) => item.id === selectedId) ?? requirements.data?.items[0];
  const pointsKey = ['project', projectId, 'test-points', active?.id] as const;
  const points = useQuery({
    queryKey: pointsKey,
    queryFn: () => httpClient.get<Paginated<TestPoint>>(`${prefix}/test-points`, {
      params: { requirement_id: active?.id, page_size: 100 },
    }).then((r) => r.data),
    enabled: Boolean(active),
  });
  const create = useMutation({
    mutationFn: async (values: { title: string; code?: string; description?: string }) => {
      if (mode === 'point') await httpClient.post(`${prefix}/test-points`, {
          title: values.title, description: values.description ?? '', requirement_id: active!.id,
        })
      else await httpClient.post(`${prefix}/test-requirements`, values);
    },
    onSuccess: async () => {
      message.success(mode === 'point' ? '测试点已添加' : '测试需求已创建');
      if (mode === 'point') await client.invalidateQueries({ queryKey: pointsKey });
      else {
        setPage(1);
        await client.invalidateQueries({ queryKey: requirementsKey });
      }
      form.resetFields();
      setMode(undefined);
    },
    onError: (error) => message.error(getErrorMessage(error)),
  });

  return (
    <>
      <SplitWorkspace sizes={[39, 61]} minimums={[30, 45]} label="调整测试需求分栏">
        <Card title="测试需求" size="small" extra={
          <Button icon={<PlusOutlined />} onClick={() => setMode('requirement')}>新建需求</Button>
        }>
          {requirements.isError ? <ErrorState error={requirements.error} onRetry={requirements.refetch} /> : (
            <List loading={requirements.isFetching} dataSource={requirements.data?.items}
              locale={{ emptyText: '暂无需求，可新建测试需求' }}
              pagination={requirements.data && requirements.data.total > 10 ? {
                current: page, pageSize: 10, total: requirements.data.total, onChange: setPage,
              } : false}
              renderItem={(item) => (
                <List.Item>
                  <Button type={active?.id === item.id ? 'primary' : 'text'} onClick={() => select(item.id)}>
                    {item.code} · {item.title}
                  </Button>
                </List.Item>
              )} />
          )}
        </Card>
        <Card title={active?.title ?? '测试点'} size="small" extra={active && (
          <Button icon={<PlusOutlined />} onClick={() => setMode('point')}>添加测试点</Button>
        )}>
          {active ? <div className="atp-page-shell">
            <Space wrap><Tag>{active.priority}</Tag><span>{active.description || '暂无需求描述'}</span></Space>
            {points.isError ? <ErrorState error={points.error} onRetry={points.refetch} /> : (
              <List loading={points.isFetching} dataSource={points.data?.items}
                locale={{ emptyText: '此需求暂无测试点' }}
                renderItem={(point) => <List.Item><List.Item.Meta title={point.title} description={point.description} /></List.Item>} />
            )}
          </div> : <EmptyState description="选择需求以查看测试点" />}
        </Card>
      </SplitWorkspace>
      <Modal title={mode === 'point' ? '添加测试点' : '新建测试需求'} open={Boolean(mode)}
        onCancel={() => { form.resetFields(); setMode(undefined); }}
        onOk={() => form.submit()} confirmLoading={create.isPending}>
        <Form form={form} layout="vertical" onFinish={(values) => create.mutate(values)}>
          {mode === 'requirement' && <Form.Item name="code" label="需求编号"
            rules={[{ required: true, whitespace: true, message: '请输入需求编号' }]}>
            <Input maxLength={80} />
          </Form.Item>}
          <Form.Item name="title" label="名称" rules={[{ required: true, whitespace: true, message: '请输入名称' }]}><Input /></Form.Item>
          <Form.Item name="description" label="说明"><Input.TextArea rows={3} /></Form.Item>
        </Form>
      </Modal>
    </>
  );
}
