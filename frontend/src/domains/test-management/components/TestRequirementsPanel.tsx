/**
 * 测试需求与测试点管理面板：支持服务端分页检索、需求与测试点完整增删改、优先级维护与防误删关联保护。
 */
import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, List, Modal, Popconfirm, Select, Space, Tag } from 'antd';
import { useState } from 'react';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { Paginated, Schemas } from '@/shared/api/types';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { RequirementCasesCard } from '@/domains/test-management/components/RequirementCasesCard';

type Requirement = Schemas['TestRequirementOut'];
type TestPoint = Schemas['TestPointOut'];

type ModalState =
  | { kind: 'req-create' }
  | { kind: 'req-edit'; target: Requirement }
  | { kind: 'point-create' }
  | { kind: 'point-edit'; target: TestPoint }
  | null;

const MODAL_TITLES: Record<string, string> = { 'req-create': '新建测试需求', 'req-edit': '编辑测试需求', 'point-create': '添加测试点', 'point-edit': '编辑测试点' };

export function TestRequirementsPanel({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const prefix = `/projects/${projectId}`;

  const [reqPage, setReqPage] = useState(1);
  const [reqKeyword, setReqKeyword] = useState('');
  const [pointPage, setPointPage] = useState(1);
  const [pointKeyword, setPointKeyword] = useState('');
  const [selectedId, setSelectedId] = useState<number>();
  const [modalState, setModalState] = useState<ModalState>(null);
  const [form] = Form.useForm<{ title: string; code?: string; priority?: string; description?: string }>();

  const requirements = useQuery({
    queryKey: ['project', projectId, 'test-requirements', reqPage, reqKeyword],
    queryFn: () =>
      httpClient
        .get<Paginated<Requirement>>(`${prefix}/test-requirements`, {
          params: { page: reqPage, page_size: 10, keyword: reqKeyword || undefined },
        })
        .then((r) => r.data),
  });

  const active = requirements.data?.items.find((item) => item.id === selectedId) ?? requirements.data?.items[0];

  const points = useQuery({
    queryKey: ['project', projectId, 'test-points', active?.id, pointPage, pointKeyword],
    queryFn: () =>
      httpClient
        .get<Paginated<TestPoint>>(`${prefix}/test-points`, {
          params: { requirement_id: active?.id, page: pointPage, page_size: 20, keyword: pointKeyword || undefined },
        })
        .then((r) => r.data),
    enabled: Boolean(active),
  });

  const saveMutation = useMutation({
    mutationFn: async (values: { title: string; code?: string; priority?: string; description?: string }) => {
      if (!modalState) return;
      if (modalState.kind === 'req-create') {
        await httpClient.post(`${prefix}/test-requirements`, { ...values, priority: values.priority || 'P1' });
      } else if (modalState.kind === 'req-edit') {
        await httpClient.patch(`${prefix}/test-requirements/${modalState.target.id}`, { title: values.title, priority: values.priority, description: values.description ?? '' });
      } else if (modalState.kind === 'point-create') {
        await httpClient.post(`${prefix}/test-points`, { title: values.title, priority: values.priority || 'P2', description: values.description ?? '', requirement_id: active!.id });
      } else {
        await httpClient.patch(`${prefix}/test-points/${modalState.target.id}`, { title: values.title, priority: values.priority, description: values.description ?? '' });
      }
    },
    onSuccess: async () => {
      message.success('已保存');
      await client.invalidateQueries({ queryKey: ['project', projectId, 'test-requirements'] });
      await client.invalidateQueries({ queryKey: ['project', projectId, 'test-points'] });
      form.resetFields();
      setModalState(null);
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  const deleteReqMutation = useMutation({
    mutationFn: (id: number) => httpClient.delete(`${prefix}/test-requirements/${id}`),
    onSuccess: async () => {
      message.success('需求已软删除（关联用例保持独立不被静默删除）');
      setSelectedId(undefined);
      await client.invalidateQueries({ queryKey: ['project', projectId, 'test-requirements'] });
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  const deletePointMutation = useMutation({
    mutationFn: (id: number) => httpClient.delete(`${prefix}/test-points/${id}`),
    onSuccess: async () => {
      message.success('测试点已软删除');
      await client.invalidateQueries({ queryKey: ['project', projectId, 'test-points'] });
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  const openModal = (next: NonNullable<ModalState>) => {
    setModalState(next);
    if (next.kind === 'req-edit') {
      form.setFieldsValue({ title: next.target.title, priority: next.target.priority, description: next.target.description });
    } else if (next.kind === 'point-edit') {
      form.setFieldsValue({ title: next.target.title, priority: next.target.priority, description: next.target.description });
    } else {
      form.resetFields();
      form.setFieldsValue({ priority: next.kind === 'req-create' ? 'P1' : 'P2' });
    }
  };

  return (
    <>
      <SplitWorkspace sizes={[40, 60]} minimums={[30, 45]} label="调整测试需求分栏">
        <Card
          title={`测试需求 (${requirements.data?.total ?? 0})`}
          size="small"
          extra={<Button size="small" icon={<PlusOutlined />} onClick={() => openModal({ kind: 'req-create' })}>新建需求</Button>}
        >
          <Input.Search
            size="small"
            allowClear
            placeholder="搜索需求编号或标题"
            style={{ marginBottom: 10 }}
            onSearch={(val) => { setReqKeyword(val); setReqPage(1); }}
          />
          {requirements.isError ? (
            <ErrorState error={requirements.error} onRetry={requirements.refetch} />
          ) : (
            <List
              size="small"
              loading={requirements.isFetching}
              dataSource={requirements.data?.items}
              locale={{ emptyText: '暂无需求，可新建测试需求' }}
              pagination={
                (requirements.data?.total ?? 0) > 10
                  ? { current: reqPage, pageSize: 10, total: requirements.data?.total, onChange: setReqPage }
                  : false
              }
              renderItem={(item) => (
                <List.Item
                  style={{
                    cursor: 'pointer',
                    padding: '6px 8px',
                    borderRadius: 6,
                    background: active?.id === item.id ? 'var(--ant-color-primary-bg)' : undefined,
                  }}
                  onClick={() => { setSelectedId(item.id); setPointPage(1); }}
                  actions={[
                    <Button key="edit" size="small" type="text" icon={<EditOutlined />} onClick={(e) => { e.stopPropagation(); openModal({ kind: 'req-edit', target: item }); }} />,
                    <Popconfirm key="del" title="确认软删此需求？关联测试用例不会被删除。" onConfirm={(e) => { e?.stopPropagation(); deleteReqMutation.mutate(item.id); }}>
                      <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={(e) => e.stopPropagation()} />
                    </Popconfirm>,
                  ]}
                >
                  <Space size={6} wrap>
                    <Tag>{item.priority}</Tag>
                    <span>{item.code} · {item.title}</span>
                  </Space>
                </List.Item>
              )}
            />
          )}
        </Card>

        <Card
          title={active ? `测试点 · ${active.title} (${points.data?.total ?? 0})` : '测试点'}
          size="small"
          extra={active && <Button size="small" icon={<PlusOutlined />} onClick={() => openModal({ kind: 'point-create' })}>添加测试点</Button>}
        >
          {active ? (
            <Space direction="vertical" size={10} style={{ width: '100%' }}>
              <Space wrap>
                <Tag color="blue">{active.code}</Tag>
                <Tag>{active.priority}</Tag>
                <span>{active.description || '暂无需求描述'}</span>
              </Space>
              <Input.Search
                size="small"
                allowClear
                placeholder="检索当前需求下的测试点"
                style={{ width: 260 }}
                onSearch={(v) => { setPointKeyword(v); setPointPage(1); }}
              />
              {points.isError ? (
                <ErrorState error={points.error} onRetry={points.refetch} />
              ) : (
                <List
                  size="small"
                  loading={points.isFetching}
                  dataSource={points.data?.items}
                  locale={{ emptyText: '此需求暂无测试点' }}
                  pagination={
                    (points.data?.total ?? 0) > 20
                      ? { current: pointPage, pageSize: 20, total: points.data?.total, onChange: setPointPage }
                      : false
                  }
                  renderItem={(point) => (
                    <List.Item
                      actions={[
                        <Button key="edit" size="small" type="link" onClick={() => openModal({ kind: 'point-edit', target: point })}>编辑</Button>,
                        <Popconfirm key="del" title="确认软删除此测试点？" onConfirm={() => deletePointMutation.mutate(point.id)}>
                          <Button size="small" type="link" danger>删除</Button>
                        </Popconfirm>,
                      ]}
                    >
                      <List.Item.Meta
                        title={<Space><Tag>{point.priority}</Tag><span>{point.title}</span></Space>}
                        description={point.description || '—'}
                      />
                    </List.Item>
                  )}
                />
              )}
              <RequirementCasesCard projectId={projectId} requirementId={active.id} points={points.data?.items ?? []} />
            </Space>
          ) : (
            <EmptyState description="选择左侧需求以查看与维护测试点" />
          )}
        </Card>
      </SplitWorkspace>

      <Modal
        title={modalState ? MODAL_TITLES[modalState.kind] : ''}
        open={Boolean(modalState)}
        onCancel={() => { form.resetFields(); setModalState(null); }}
        onOk={() => form.submit()}
        confirmLoading={saveMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(values) => saveMutation.mutate(values)}>
          {modalState?.kind === 'req-create' && (
            <Form.Item name="code" label="需求编号" rules={[{ required: true, whitespace: true, message: '请输入需求编号' }]}>
              <Input maxLength={80} placeholder="例如：REQ-PAY-001" />
            </Form.Item>
          )}
          <Form.Item name="title" label="名称" rules={[{ required: true, whitespace: true, message: '请输入名称' }]}><Input /></Form.Item>
          <Form.Item name="priority" label="优先级"><Select options={['P0', 'P1', 'P2', 'P3'].map((p) => ({ value: p, label: p }))} /></Form.Item>
          <Form.Item name="description" label="说明"><Input.TextArea rows={3} /></Form.Item>
        </Form>
      </Modal>
    </>
  );
}
