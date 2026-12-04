/**
 * 数据工厂页面：提供规则配置、实时生成预览、数据模板新建与预览、数据池批量造数/清理与 JSON 导出能力。
 */
import { ClearOutlined, DownloadOutlined, EyeOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { dataFactoryApi } from '@/domains/data-factory/api/dataFactoryApi';
import {
  DataTemplateCreateModal,
  DataTemplatePreviewDrawer,
} from '@/domains/data-factory/components/DataTemplateModals';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DataTemplateOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DataFactoryPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [toolName, setToolName] = useState<'faker_batch' | 'polyfactory_batch'>('faker_batch');
  const [count, setCount] = useState(3);
  const [seed, setSeed] = useState<number>();
  const [fields, setFields] = useState(['name', 'phone', 'email']);
  const [previewText, setPreviewText] = useState('');
  const [poolModalOpen, setPoolModalOpen] = useState(false);
  const [templateModalOpen, setTemplateModalOpen] = useState(false);
  const [previewTemplate, setPreviewTemplate] = useState<DataTemplateOut | null>(null);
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

  const templates = useMemo(() => templatesQuery.data ?? [], [templatesQuery.data]);

  useRegisterPageContext(
    {
      resource_type: 'data_template',
      resource_ids: templates.map((t) => t.id),
      selected_resource_ids: previewTemplate ? [previewTemplate.id] : [],
      allowed_actions: ['read', 'create', 'preview'],
      context_reference: previewTemplate?.name ?? '',
      summary: previewTemplate ? `数据模板：${previewTemplate.name}` : `数据工厂（${templates.length} 个模板）`,
    },
    [templates, previewTemplate],
  );

  const invokeMutation = useMutation({
    mutationFn: () =>
      dataFactoryApi.invoke(projectId!, toolName, {
        count,
        seed,
        ...(toolName === 'faker_batch' ? { fields: Object.fromEntries(fields.map((field) => [field, field])) } : {}),
      }),
    onSuccess: (res) => {
      setPreviewText(safeJsonStringify(res));
      message.success('生成预览成功');
    },
    onError: (e) => message.error(getErrorMessage(e, '生成失败')),
  });

  const generatePoolMutation = useMutation({
    mutationFn: (v: { name: string; count: number; seed?: number; template_id?: number; mode: 'normal' | 'boundary' | 'abnormal' }) =>
      dataFactoryApi.generatePool(projectId!, v),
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
    downloadBlob(new Blob([previewText], { type: 'application/json' }), `data-factory-${toolName}.json`);
  };

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="数据工厂"
        subtitle="结构化测试数据生成规则预览、数据模板新建与样例预览、数据池批量造数与生命周期清理"
        extra={
          <Space>
            <Button icon={<PlusOutlined />} onClick={() => setTemplateModalOpen(true)}>新建模板</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setPoolModalOpen(true)}>生成数据池</Button>
          </Space>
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
                  <Space direction="vertical" className="atp-full-width" size={10}>
                    <Space wrap>
                      <Select
                        value={toolName}
                        onChange={setToolName}
                        style={{ width: 220 }}
                        options={[
                          { value: 'faker_batch', label: '用户与身份数据' },
                          { value: 'polyfactory_batch', label: '订单数据' },
                        ]}
                      />
                      <Button
                        type="primary"
                        icon={<PlayCircleOutlined />}
                        loading={invokeMutation.isPending}
                        disabled={toolName === 'faker_batch' && !fields.length}
                        onClick={() => invokeMutation.mutate()}
                      >
                        生成预览
                      </Button>
                      <Button icon={<DownloadOutlined />} disabled={!previewText} onClick={handleExportPreview}>
                        导出 JSON
                      </Button>
                    </Space>
                    <Form layout="vertical">
                      {toolName === 'faker_batch' && (
                        <Form.Item label="生成字段">
                          <Select
                            aria-label="生成字段"
                            mode="multiple"
                            value={fields}
                            onChange={setFields}
                            options={Object.entries({ name: '姓名', phone: '手机号', email: '邮箱', id_card: '证件号', uuid: '唯一标识' })
                              .map(([value, label]) => ({ value, label }))}
                          />
                        </Form.Item>
                      )}
                      <Form.Item label="生成数量">
                        <InputNumber aria-label="生成数量" min={1} max={100} precision={0} value={count} onChange={(value) => setCount(value ?? 1)} />
                      </Form.Item>
                      <Form.Item label="随机种子">
                        <InputNumber aria-label="随机种子" precision={0} value={seed} onChange={(value) => setSeed(value ?? undefined)} />
                      </Form.Item>
                    </Form>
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
                    { title: '记录条数', width: 95, render: (_, pool) => pool.records_json.length },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 185,
                      render: (_, r) => (
                        <Space size={4}>
                          <Button
                            size="small"
                            type="link"
                            icon={<DownloadOutlined />}
                            onClick={() =>
                              void dataFactoryApi
                                .exportPool(projectId, r.id, 'json')
                                .then((blob) => downloadBlob(blob, `data-pool-${r.id}.json`))
                                .catch((e) => message.error(getErrorMessage(e, '导出失败')))
                            }
                          >
                            导出
                          </Button>
                          <Popconfirm title="清理此数据池？" onConfirm={() => cleanupMutation.mutate(r.id)}>
                            <Button size="small" danger icon={<ClearOutlined />} loading={cleanupMutation.isPending}>
                              清理
                            </Button>
                          </Popconfirm>
                        </Space>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'templates',
              label: `数据模板 (${templates.length})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={templatesQuery.isFetching}
                  dataSource={templates}
                  columns={[
                    { title: '模板名称', dataIndex: 'name' },
                    { title: '说明', dataIndex: 'description', ellipsis: true, render: (v: string) => v || '-' },
                    { title: '字段数', width: 110, render: (_, template) => <Tag>{Object.keys(template.schema_spec).length} 个字段</Tag> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 155,
                      render: (_, template) => (
                        <Space size={4}>
                          <Button size="small" type="link" icon={<EyeOutlined />} onClick={() => setPreviewTemplate(template)}>
                            预览
                          </Button>
                          <Popconfirm title="确认删除此数据模板？" onConfirm={() => void dataFactoryApi.deleteTemplate(projectId, template.id).then(() => { message.success('模板已删除'); void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.templates(projectId) }); }).catch((e) => message.error(getErrorMessage(e)))}>
                            <Button size="small" type="link" danger>删除</Button>
                          </Popconfirm>
                        </Space>
                      ),
                    },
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
        destroyOnHidden
      >
        <Form form={poolForm} layout="vertical" onFinish={(v) => generatePoolMutation.mutate(v)}>
          <Form.Item name="name" label="数据池名称" rules={[{ required: true, message: '请输入名称' }]}><Input placeholder="例如：压测账号池-01" /></Form.Item>
          <Form.Item name="count" label="生成数量" initialValue={10}><InputNumber min={1} max={200} precision={0} /></Form.Item>
          <Form.Item name="template_id" label="数据模板"><Select allowClear options={templates.map((item) => ({ value: item.id, label: item.name }))} /></Form.Item>
          <Form.Item name="mode" label="生成模式" initialValue="normal"><Select options={[{ value: 'normal', label: '常规数据' }, { value: 'boundary', label: '边界数据' }, { value: 'abnormal', label: '异常数据' }]} /></Form.Item>
          <Form.Item name="seed" label="随机种子"><InputNumber precision={0} /></Form.Item>
        </Form>
      </Modal>

      <DataTemplateCreateModal
        open={templateModalOpen}
        projectId={projectId}
        onCancel={() => setTemplateModalOpen(false)}
        onCreated={() => void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.templates(projectId) })}
      />
      <DataTemplatePreviewDrawer
        projectId={projectId}
        template={previewTemplate}
        onClose={() => setPreviewTemplate(null)}
      />
    </div>
  );
}
