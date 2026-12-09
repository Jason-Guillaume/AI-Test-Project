/**
 * 数据工厂页面：规则预览、数据模板 CRUD/克隆/预览、数据池批量造数/导入导出/清理与操作历史。
 */
import {
  ClearOutlined,
  CopyOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  EyeOutlined,
  LinkOutlined,
  PlusOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Dropdown, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { dataFactoryApi } from '@/domains/data-factory/api/dataFactoryApi';
import { DataAssetBindingsDrawer, type BindingAssetTarget } from '@/domains/data-factory/components/DataAssetBindingsDrawer';
import { DataFactoryHistoryTab } from '@/domains/data-factory/components/DataFactoryHistoryTab';
import { DataPoolImportModal } from '@/domains/data-factory/components/DataPoolImportModal';
import { DataRulePreviewTab } from '@/domains/data-factory/components/DataRulePreviewTab';
import { DataTemplateCloneModal, DataTemplateFormModal } from '@/domains/data-factory/components/DataTemplateModals';
import { DataTemplatePreviewDrawer } from '@/domains/data-factory/components/DataTemplatePreviewDrawer';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DataTemplateOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DataFactoryPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [poolModalOpen, setPoolModalOpen] = useState(false);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [templateModalOpen, setTemplateModalOpen] = useState(false);
  const [editingTemplate, setEditingTemplate] = useState<DataTemplateOut | null>(null);
  const [cloneTarget, setCloneTarget] = useState<DataTemplateOut | null>(null);
  const [previewTemplate, setPreviewTemplate] = useState<DataTemplateOut | null>(null);
  const [bindingAsset, setBindingAsset] = useState<BindingAssetTarget | null>(null);
  const [cleaningPoolId, setCleaningPoolId] = useState<number | null>(null);
  const [deletingTemplateId, setDeletingTemplateId] = useState<number | null>(null);
  const [poolForm] = Form.useForm();

  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId ?? 0),
    queryFn: () => projectsApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });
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
  const invalidateHistory = () => void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'data-factory', 'history'] });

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

  const generatePoolMutation = useMutation({
    mutationFn: (v: { name: string; count: number; seed?: number; template_id?: number; mode: 'normal' | 'boundary' | 'abnormal' }) =>
      dataFactoryApi.generatePool(projectId!, v),
    onSuccess: () => {
      message.success('测试数据池已生成');
      setPoolModalOpen(false);
      poolForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.pools(projectId!) });
      invalidateHistory();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const cleanupMutation = useMutation({
    mutationFn: (poolId: number) => {
      setCleaningPoolId(poolId);
      return dataFactoryApi.cleanupPool(projectId!, poolId);
    },
    onSuccess: () => {
      message.success('数据池已清理');
      void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.pools(projectId!) });
      invalidateHistory();
    },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setCleaningPoolId(null),
  });

  const deleteTemplateMutation = useMutation({
    mutationFn: (templateId: number) => {
      setDeletingTemplateId(templateId);
      return dataFactoryApi.deleteTemplate(projectId!, templateId);
    },
    onSuccess: () => {
      message.success('模板已删除');
      void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.templates(projectId!) });
      invalidateHistory();
    },
    onError: (e) => message.error(getErrorMessage(e)),
    onSettled: () => setDeletingTemplateId(null),
  });

  const handleExportPool = (poolId: number, fmt: 'json' | 'csv' | 'excel') => {
    const ext = fmt === 'excel' ? 'xlsx' : fmt;
    void dataFactoryApi
      .exportPool(projectId!, poolId, fmt)
      .then((blob) => downloadBlob(blob, `data-pool-${poolId}.${ext}`))
      .catch((e) => message.error(getErrorMessage(e, '导出失败')));
  };

  if (!projectId) return <ProjectRequiredState />;

  const renderPoolsTab = () => {
    if (poolsQuery.isPending) return <LoadingState tip="正在加载数据池记录..." />;
    if (poolsQuery.isError) return <ErrorState error={poolsQuery.error} onRetry={poolsQuery.refetch} />;
    if (!poolsQuery.data?.length) {
      return (
        <EmptyState
          description="暂无数据池记录，可点击右上角生成或导入数据池"
          action={<Button type="primary" icon={<PlusOutlined />} onClick={() => setPoolModalOpen(true)}>生成数据池</Button>}
        />
      );
    }
    return (
      <Table
        size="small"
        rowKey="id"
        loading={poolsQuery.isFetching}
        dataSource={poolsQuery.data}
        columns={[
          { title: '数据池名称', dataIndex: 'name' },
          { title: '记录条数', width: 90, render: (_, pool) => pool.records_json.length },
          { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
          { title: '清理时间', dataIndex: 'cleaned_at', width: 165, render: (v: string | null | undefined) => (v ? formatDateTime(v) : '未清理') },
          { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '操作',
            width: 195,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => setBindingAsset({ kind: 'pool', id: r.id, name: r.name })}>关联</Button>
                <Dropdown
                  menu={{
                    items: [
                      { key: 'json', label: '导出 JSON', onClick: () => handleExportPool(r.id, 'json') },
                      { key: 'csv', label: '导出 CSV', onClick: () => handleExportPool(r.id, 'csv') },
                      { key: 'excel', label: '导出 Excel (.xlsx)', onClick: () => handleExportPool(r.id, 'excel') },
                    ],
                  }}
                >
                  <Button size="small" type="link" icon={<DownloadOutlined />}>导出</Button>
                </Dropdown>
                <Popconfirm title="清理此数据池？" onConfirm={() => cleanupMutation.mutate(r.id)}>
                  <Button size="small" danger icon={<ClearOutlined />} disabled={r.status === 'cleaned'} loading={cleanupMutation.isPending && cleaningPoolId === r.id}>
                    清理
                  </Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  const renderTemplatesTab = () => {
    if (templatesQuery.isPending) return <LoadingState tip="正在加载数据模板..." />;
    if (templatesQuery.isError) return <ErrorState error={templatesQuery.error} onRetry={templatesQuery.refetch} />;
    if (!templates.length) {
      return (
        <EmptyState
          description="暂无数据模板，可点击右上角新建模板"
          action={<Button icon={<PlusOutlined />} onClick={() => { setEditingTemplate(null); setTemplateModalOpen(true); }}>新建模板</Button>}
        />
      );
    }
    return (
      <Table
        size="small"
        rowKey="id"
        loading={templatesQuery.isFetching}
        dataSource={templates}
        columns={[
          { title: '模板名称', dataIndex: 'name' },
          { title: '说明', dataIndex: 'description', ellipsis: true, render: (v: string) => v || '-' },
          { title: '字段数', width: 100, render: (_, tpl) => <Tag>{Object.keys(tpl.schema_spec).length} 个字段</Tag> },
          { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          {
            title: '操作',
            width: 245,
            render: (_, tpl) => (
              <Space size={4}>
                <Button size="small" type="link" icon={<EyeOutlined />} onClick={() => setPreviewTemplate(tpl)}>预览</Button>
                <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => setBindingAsset({ kind: 'template', id: tpl.id, name: tpl.name })}>关联</Button>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingTemplate(tpl); setTemplateModalOpen(true); }}>编辑</Button>
                <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => setCloneTarget(tpl)}>克隆</Button>
                <Popconfirm title="确认删除此数据模板？" onConfirm={() => deleteTemplateMutation.mutate(tpl.id)}>
                  <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deleteTemplateMutation.isPending && deletingTemplateId === tpl.id}>删除</Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    );
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="数据工厂"
        subtitle="结构化测试数据生成规则预览、数据模板 CRUD/克隆/预览、数据池导入导出与生成历史"
        extra={
          <Space>
            <Button icon={<UploadOutlined />} onClick={() => setImportModalOpen(true)}>导入数据池</Button>
            <Button icon={<PlusOutlined />} onClick={() => { setEditingTemplate(null); setTemplateModalOpen(true); }}>新建模板</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setPoolModalOpen(true)}>生成数据池</Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            { key: 'preview', label: '规则配置与生成预览', children: <DataRulePreviewTab projectId={projectId} /> },
            { key: 'pools', label: `数据池记录 (${poolsQuery.data?.length ?? 0})`, children: renderPoolsTab() },
            { key: 'templates', label: `数据模板 (${templates.length})`, children: renderTemplatesTab() },
            { key: 'history', label: '生成与操作历史', children: <DataFactoryHistoryTab projectId={projectId} /> },
          ]}
        />
      </Card>

      <Modal title="批量生成测试数据池" open={poolModalOpen} onCancel={() => setPoolModalOpen(false)} onOk={() => poolForm.submit()} confirmLoading={generatePoolMutation.isPending} destroyOnHidden>
        <Form form={poolForm} layout="vertical" onFinish={(v) => generatePoolMutation.mutate(v)}>
          <Form.Item name="name" label="数据池名称" rules={[{ required: true, message: '请输入名称' }]}><Input placeholder="例如：压测账号池-01" /></Form.Item>
          <Form.Item name="count" label="生成数量" initialValue={10}><InputNumber min={1} max={200} precision={0} /></Form.Item>
          <Form.Item name="template_id" label="数据模板"><Select allowClear options={templates.map((item) => ({ value: item.id, label: item.name }))} /></Form.Item>
          <Form.Item name="mode" label="生成模式" initialValue="normal"><Select options={[{ value: 'normal', label: '常规数据' }, { value: 'boundary', label: '边界数据' }, { value: 'abnormal', label: '异常数据' }]} /></Form.Item>
          <Form.Item name="seed" label="随机种子"><InputNumber precision={0} /></Form.Item>
        </Form>
      </Modal>

      <DataPoolImportModal open={importModalOpen} projectId={projectId} environments={envsQuery.data ?? []} onCancel={() => setImportModalOpen(false)} onSuccess={() => { void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.pools(projectId) }); invalidateHistory(); }} />
      <DataTemplateFormModal open={templateModalOpen} projectId={projectId} editingTemplate={editingTemplate} onCancel={() => { setTemplateModalOpen(false); setEditingTemplate(null); }} onSuccess={() => { void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.templates(projectId) }); invalidateHistory(); }} />
      <DataTemplateCloneModal projectId={projectId} cloneTarget={cloneTarget} onCancel={() => setCloneTarget(null)} onSuccess={() => { void queryClient.invalidateQueries({ queryKey: queryKeys.dataFactory.templates(projectId) }); invalidateHistory(); }} />
      <DataTemplatePreviewDrawer projectId={projectId} template={previewTemplate} onClose={() => setPreviewTemplate(null)} />
      <DataAssetBindingsDrawer projectId={projectId} asset={bindingAsset} onClose={() => setBindingAsset(null)} />
    </div>
  );
}
