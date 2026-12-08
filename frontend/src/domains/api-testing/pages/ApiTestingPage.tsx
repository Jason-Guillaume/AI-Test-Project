/**
 * 接口测试主页面：左侧共享目录树与服务端分页目录 + 右侧请求响应调试工作台 + 导入与调试历史。
 */
import { DownloadOutlined, FolderAddOutlined, HistoryOutlined, ImportOutlined, PlusOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Form, Input, Modal, Select, Space, Table, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  apiTestingApi, type CollectionSelection, selectionToQueryParams,
} from '@/domains/api-testing/api/apiTestingApi';
import { ApiCollectionModal } from '@/domains/api-testing/components/ApiCollectionModal';
import { ApiDirectorySidebar } from '@/domains/api-testing/components/ApiDirectorySidebar';
import { ApiImportModal } from '@/domains/api-testing/components/ApiImportModal';
import { ApiLinkedCasesPanel } from '@/domains/api-testing/components/ApiLinkedCasesPanel';
import { ApiRequestWorkbench } from '@/domains/api-testing/components/ApiRequestWorkbench';
import { useApiCollectionTreeData } from '@/domains/api-testing/hooks/useApiCollectionTreeData';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { TestCaseOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ApiTestingPage() {
  const { message } = App.useApp();
  const { projectId } = useWorkspace();
  const [searchParams] = useSearchParams();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [methodFilter, setMethodFilter] = useState<string | undefined>(undefined);
  const [selection, setSelection] = useState<CollectionSelection>({ kind: 'all' });
  const [selectedApiId, setSelectedApiId] = useState<number | undefined>(() => {
    const raw = searchParams.get('apiId');
    return raw && Number(raw) > 0 ? Number(raw) : undefined;
  });
  const [apiModalOpen, setApiModalOpen] = useState(false);
  const [colModalOpen, setColModalOpen] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [rightTab, setRightTab] = useState<'debug' | 'cases'>('debug');
  const [casePreset, setCasePreset] = useState<{ key: number; apiId: number; testCase: TestCaseOut } | null>(null);
  const [form] = Form.useForm();

  useEffect(() => {
    setPage(1);
    setSelection({ kind: 'all' });
    setSelectedApiId(undefined);
    setCasePreset(null);
  }, [projectId]);

  const {
    collections, treeNodes, treeLoading, treeError, refetchTree,
    uncategorizedCount, totalAllApis, invalidateApiAssets,
  } = useApiCollectionTreeData(projectId);

  const scopeParams = selectionToQueryParams(selection);
  const apisQuery = useQuery({
    queryKey: queryKeys.apiTesting.apis(projectId ?? 0, { page, pageSize, keyword, method: methodFilter, ...scopeParams }),
    queryFn: () =>
      apiTestingApi.listApis(projectId!, {
        page, page_size: pageSize, keyword: keyword || undefined, method: methodFilter, ...scopeParams,
      }),
    enabled: Boolean(projectId),
    placeholderData: keepPreviousData,
  });
  const selectedApiQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'api-detail', selectedApiId],
    queryFn: () => apiTestingApi.getApi(projectId!, selectedApiId!),
    enabled: Boolean(projectId && selectedApiId),
  });
  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId ?? 0),
    queryFn: () => projectsApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });
  const historiesQuery = useQuery({
    queryKey: queryKeys.apiTesting.debugHistories(projectId ?? 0),
    queryFn: () => apiTestingApi.listDebugHistories(projectId!),
    enabled: Boolean(projectId && historyOpen),
  });

  const activeApi =
    (apisQuery.data?.items ?? []).find((item) => item.id === selectedApiId) ??
    (selectedApiId && selectedApiQuery.data?.id === selectedApiId ? selectedApiQuery.data : (apisQuery.data?.items ?? [])[0]);

  const linkedCasesCountQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'test-cases', 'api-count', activeApi?.id ?? 0],
    queryFn: () => testManagementApi.listCases(projectId!, { api_definition_id: activeApi!.id, page: 1, page_size: 1 }),
    enabled: Boolean(projectId && activeApi?.id),
  });

  const createApiMutation = useMutation({
    mutationFn: (v: { name: string; method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; path: string; collection_id?: number }) =>
      apiTestingApi.createApi(projectId!, {
        name: v.name, method: v.method, path: v.path, collection_id: v.collection_id ?? null, description: '', body_type: 'json',
      }),
    onSuccess: (created) => {
      message.success('接口已创建');
      setApiModalOpen(false);
      form.resetFields();
      setSelectedApiId(created.id);
      setCasePreset(null);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createCollectionMutation = useMutation({
    mutationFn: (v: { name: string; parent_id?: number; description?: string }) =>
      apiTestingApi.createCollection(projectId!, { name: v.name, parent_id: v.parent_id ?? null, description: v.description ?? '' }),
    onSuccess: () => {
      message.success('接口目录已创建');
      setColModalOpen(false);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const cloneApiMutation = useMutation({
    mutationFn: (apiId: number) => apiTestingApi.cloneApi(projectId!, apiId),
    onSuccess: (cloned) => {
      message.success(`已复制接口：${cloned.name}`);
      setSelectedApiId(cloned.id);
      setCasePreset(null);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteApiMutation = useMutation({
    mutationFn: (apiId: number) => apiTestingApi.deleteApi(projectId!, apiId),
    onSuccess: (_, deletedId) => {
      message.success('接口已软删除至回收站');
      if (selectedApiId === deletedId) { setSelectedApiId(undefined); setCasePreset(null); }
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleExportOpenapi = async () => {
    try {
      const blob = await apiTestingApi.exportOpenapi(projectId!, selectionToQueryParams(selection));
      downloadBlob(blob, `project_${projectId}_apis_openapi.json`);
      message.success('OpenAPI 集合导出成功');
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  if (!projectId) return <ProjectRequiredState />;
  if (apisQuery.isError) return <ErrorState error={apisQuery.error} onRetry={apisQuery.refetch} />;

  const selectedCollectionId = selection.kind === 'collection' ? selection.id : undefined;
  const apis = apisQuery.data?.items ?? [];

  const openCreateApiModal = () => {
    form.resetFields();
    form.setFieldsValue({ method: 'GET', collection_id: selectedCollectionId });
    setApiModalOpen(true);
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="接口测试"
        subtitle="支持集合树与服务端分页检索、拖拽预览导入、可视化请求调试与历史回查。"
        extra={
          <Space wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setColModalOpen(true)}>新建目录</Button>
            <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>导入接口</Button>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExportOpenapi()}>导出 OpenAPI</Button>
            <Button icon={<HistoryOutlined />} onClick={() => setHistoryOpen(true)}>调试历史</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreateApiModal}>新建接口</Button>
          </Space>
        }
      />

      <SplitWorkspace sizes={[26, 74]} minimums={[18, 55]} label="调整接口目录宽度">
        <ApiDirectorySidebar
          key={projectId}
          collectionTree={treeNodes}
          selection={selection}
          totalAllApis={totalAllApis}
          uncategorizedCount={uncategorizedCount}
          treeLoading={treeLoading}
          treeError={treeError}
          onRetryTree={refetchTree}
          apis={apis}
          total={apisQuery.data?.total ?? 0}
          page={page}
          pageSize={pageSize}
          loading={apisQuery.isFetching}
          selectedApiId={activeApi?.id}
          methodFilter={methodFilter}
          onSelectCollection={(next) => { setSelection(next); setPage(1); setCasePreset(null); }}
          onSearch={(kw) => { setKeyword(kw); setPage(1); setCasePreset(null); }}
          onMethodFilterChange={(m) => { setMethodFilter(m); setPage(1); setCasePreset(null); }}
          onPageChange={(nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); setCasePreset(null); }}
          onSelectApi={(api) => { setSelectedApiId(api.id); setCasePreset(null); }}
          onCloneApi={(id) => cloneApiMutation.mutate(id)}
          onDeleteApi={(id) => deleteApiMutation.mutate(id)}
        />

        {activeApi ? (
          <Tabs
            size="small"
            activeKey={rightTab}
            onChange={(k) => setRightTab(k as 'debug' | 'cases')}
            items={[
              {
                key: 'debug', label: '请求调试',
                children: (
                  <ApiRequestWorkbench
                    key={activeApi.id} projectId={projectId} apiDef={activeApi} environments={envsQuery.data ?? []}
                    casePreset={casePreset?.apiId === activeApi.id ? casePreset : null}
                  />
                ),
              },
              {
                key: 'cases', label: `关联用例 (${linkedCasesCountQuery.data?.total ?? 0})`,
                children: (
                  <ApiLinkedCasesPanel
                    key={activeApi.id} projectId={projectId} apiDef={activeApi}
                    onLoadToWorkbench={(tc) => {
                      setCasePreset({ key: Date.now(), apiId: activeApi.id, testCase: tc });
                      setRightTab('debug');
                      message.success(`已载入用例「${tc.title}」到调试台`);
                    }}
                  />
                ),
              },
            ]}
          />
        ) : (
          <Card size="small"><EmptyState description="请在左侧选择接口或点击「新建接口」开始调试" /></Card>
        )}
      </SplitWorkspace>

      <Modal title="新建接口" open={apiModalOpen} onCancel={() => setApiModalOpen(false)} onOk={() => form.submit()} confirmLoading={createApiMutation.isPending} destroyOnHidden>
        <Form form={form} layout="vertical" onFinish={(v) => createApiMutation.mutate(v)}>
          <Form.Item name="name" label="接口名称" rules={[{ required: true, message: '请输入接口名称' }]}><Input placeholder="例如：查询订单详情" /></Form.Item>
          <Form.Item name="method" label="请求方法" initialValue="GET"><Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))} /></Form.Item>
          <Form.Item name="path" label="接口路径" rules={[{ required: true, message: '请输入路径' }]}><Input placeholder="/api/v1/orders/{id}" /></Form.Item>
          <Form.Item name="collection_id" label="所属目录" initialValue={selectedCollectionId}>
            <Select allowClear placeholder="不选则放入未分类接口" options={collections.map((c) => ({ value: c.id, label: c.name }))} />
          </Form.Item>
        </Form>
      </Modal>

      <ApiCollectionModal open={colModalOpen} mode="create" collections={collections} loading={createCollectionMutation.isPending} onCancel={() => setColModalOpen(false)} onSubmit={(v) => createCollectionMutation.mutate(v)} />
      <ApiImportModal key={selectedCollectionId ?? 'root'} projectId={projectId} open={importOpen} collections={collections} defaultCollectionId={selectedCollectionId} onClose={() => setImportOpen(false)} />

      <Drawer title="接口调试历史" open={historyOpen} onClose={() => setHistoryOpen(false)} width={720} destroyOnHidden>
        <Table
          size="small" rowKey="id" loading={historiesQuery.isFetching} dataSource={historiesQuery.data ?? []}
          columns={[
            { title: '方法', dataIndex: 'method', width: 75, render: (v: string) => <MethodTag method={v} /> },
            { title: '请求 URL', dataIndex: 'resolved_url', ellipsis: true },
            { title: '状态码', dataIndex: 'response_status', width: 85, render: (v: number | null) => <Tag color={v && v < 400 ? 'success' : 'error'}>{v ?? 'ERR'}</Tag> },
            { title: '耗时', dataIndex: 'duration_ms', width: 85, render: (v: number) => formatDuration(v) },
            { title: '时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Drawer>
    </div>
  );
}
