/**
 * 数据工厂页面：提供规则配置、实时生成预览、数据模板、数据池批量造数/清理与 JSON 导出能力。
 */
import { ClearOutlined, DownloadOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, InputNumber, Modal, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { dataFactoryApi } from '@/domains/data-factory/api/dataFactoryApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DataFactoryPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [toolName, setToolName] = useState('generate_user');
  const [payloadText, setPayloadText] = useState('{\n  "count": 3,\n  "locale": "zh_CN"\n}');
  const [previewText, setPreviewText] = useState('');
  const [poolModalOpen, setPoolModalOpen] = useState(false);
  const [poolForm] = Form.useForm();

  const poolsQuery = useQuery({
    queryKey: queryKeys.dataFactory.pools(projectId ?? 0),
    queryFn: () => dataFactoryApi.listPools(projectId!),
    enabled: Boolean(projectId),
  });
  const templatesQuery = useQuery({
    queryKey: queryKeys.dataFactory.templates(projectId ?? 0),
    queryFn: () => dataFactoryApi.listTemplates(projectId!),
    enabled: Boolean(projectId),
  });

  const invokeMutation = useMutation({
    mutationFn: () => {
      const parsed = safeJsonParse<Record<string, unknown>>(payloadText || '{}');
      if (!parsed.ok) throw new Error('输入参数必须是合法 JSON');
      return dataFactoryApi.invoke(projectId!, toolName, parsed.data);
    },
    onSuccess: (res) => {
      setPreviewText(safeJsonStringify(res));
      message.success('生成预览成功');
    },
    onError: (e) => message.error(getErrorMessage(e, '生成失败')),
  });

  const generatePoolMutation = useMutation({
    mutationFn: (v: { name: string; count: number }) =>
      dataFactoryApi.generatePool(projectId!, { name: v.name, count: v.count, mode: 'normal' }),
    onSuccess: () => {
      message.success('测试数据池已生成');
      setPoolModalOpen(false);
      poolForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.pools(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const cleanupMutation = useMutation({
    mutationFn: (poolId: number) => dataFactoryApi.cleanupPool(projectId!, poolId),
    onSuccess: () => {
      message.success('数据池已清理');
      void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.pools(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleExportPreview = () => {
    if (!previewText) return;
    const blob = new Blob([previewText], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `data-factory-${toolName}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="数据工厂"
        subtitle="结构化测试数据生成规则预览、模板管理、数据池批量造数与生命周期清理"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setPoolModalOpen(true)}>
            生成数据池
          </Button>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'preview',
              label: '规则配置与生成预览',
              children: (
                <div className="atp-split-pane" style={{ gridTemplateColumns: '1fr 1fr' }}>
                  <Space direction="vertical" style={{ width: '100%' }} size={10}>
                    <Space wrap>
                      <Select
                        value={toolName}
                        onChange={setToolName}
                        style={{ width: 220 }}
                        options={[
                          { value: 'generate_user', label: '用户信息生成器 (user)' },
                          { value: 'generate_phone', label: '手机号生成器 (phone)' },
                          { value: 'generate_email', label: '邮箱生成器 (email)' },
                          { value: 'generate_id_card', label: '证件号生成器 (id_card)' },
                          { value: 'generate_order', label: '订单数据生成器 (order)' },
                        ]}
                      />
                      <Button
                        type="primary"
                        icon={<PlayCircleOutlined />}
                        loading={invokeMutation.isPending}
                        onClick={() => invokeMutation.mutate()}
                      >
                        生成预览
                      </Button>
                      <Button icon={<DownloadOutlined />} disabled={!previewText} onClick={handleExportPreview}>
                        导出 JSON
                      </Button>
                    </Space>
                    <CodeEditor
                      title="生成参数配置"
                      language="json"
                      height={220}
                      value={payloadText}
                      onChange={setPayloadText}
                    />
                  </Space>
                  <CodeEditor
                    title="生成预览结果"
                    language="json"
                    readOnly
                    height={260}
                    value={previewText || '// 点击左侧「生成预览」查看实时生成的测试数据'}
                  />
                </div>
              ),
            },
            {
              key: 'pools',
              label: `数据池记录 (${poolsQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={poolsQuery.isFetching}
                  dataSource={poolsQuery.data ?? []}
                  columns={[
                    { title: '数据池名称', dataIndex: 'name' },
                    { title: '记录条数', dataIndex: 'item_count', width: 95 },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 110,
                      render: (_, r) => (
                        <Button
                          size="small"
                          danger
                          icon={<ClearOutlined />}
                          loading={cleanupMutation.isPending}
                          onClick={() => cleanupMutation.mutate(r.id)}
                        >
                          清理
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'templates',
              label: `数据模板 (${templatesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={templatesQuery.isFetching}
                  dataSource={templatesQuery.data ?? []}
                  columns={[
                    { title: '模板名称', dataIndex: 'name' },
                    { title: '分类', dataIndex: 'category', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="批量生成测试数据池"
        open={poolModalOpen}
        onCancel={() => setPoolModalOpen(false)}
        onOk={() => poolForm.submit()}
        confirmLoading={generatePoolMutation.isPending}
        destroyOnClose
      >
        <Form form={poolForm} layout="vertical" onFinish={(v) => generatePoolMutation.mutate(v)}>
          <Form.Item name="name" label="数据池名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：压测账号池-01" />
          </Form.Item>
          <Form.Item name="count" label="生成数量" initialValue={10}>
            <InputNumber min={1} max={500} style={{ width: 160 }} />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
