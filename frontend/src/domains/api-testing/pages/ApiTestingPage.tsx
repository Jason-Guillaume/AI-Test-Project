/**
 * 接口测试主页面：左侧集合与接口目录树 + 右侧请求响应调试工作台 + 导入与调试历史抽屉。
 */
import { FolderAddOutlined, HistoryOutlined, ImportOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Form, Input, Modal, Select, Space, Table, Tag, Tree } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useState } from 'react';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { ApiRequestWorkbench } from '@/domains/api-testing/components/ApiRequestWorkbench';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiCollectionOut, ApiDefinitionOut } from '@/shared/api/types';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

function buildApiDirectory(collections: ApiCollectionOut[], apis: ApiDefinitionOut[]): DataNode[] {
  const byId = new Map(collections.map((item) => [item.id, { key: `collection-${item.id}`, title: item.name, selectable: false, children: [] as DataNode[] }]));
  const roots: DataNode[] = [];
  collections.forEach((item) => {
    const node = byId.get(item.id)!;
    const parent = item.parent_id ? byId.get(item.parent_id) : undefined;
    (parent && parent !== node ? parent.children : roots).push(node);
  });
  apis.forEach((item) => {
    const target = item.collection_id ? byId.get(item.collection_id)?.children : undefined;
    (target ?? roots).push({
      key: `api-${item.id}`,
      title: <span title={item.path}><MethodTag method={item.method} />{item.name}</span>,
      isLeaf: true,
    });
  });
  return roots;
}

export function ApiTestingPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [keyword, setKeyword] = useState('');
  const [selectedApi, setSelectedApi] = useState<ApiDefinitionOut | null>(null);
  const [modalMode, setModalMode] = useState<'api' | 'collection' | 'import' | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [form] = Form.useForm();

  const collectionsQuery = useQuery({
    queryKey: queryKeys.apiTesting.collections(projectId ?? 0),
    queryFn: () => apiTestingApi.listCollections(projectId!),
    enabled: Boolean(projectId),
  });
  const apisQuery = useQuery({
    queryKey: queryKeys.apiTesting.apis(projectId ?? 0, { keyword }),
    queryFn: () => apiTestingApi.listApis(projectId!, { page: 1, page_size: 100, keyword: keyword || undefined }),
    enabled: Boolean(projectId),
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

  const createApiMutation = useMutation({
    mutationFn: (v: { name: string; method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'; path: string; collection_id?: number }) =>
      apiTestingApi.createApi(projectId!, {
        name: v.name,
        method: v.method,
        path: v.path,
        collection_id: v.collection_id ?? null,
        description: '',
        body_type: 'json',
      }),
    onSuccess: (created) => {
      message.success('接口已创建');
      setModalMode(null);
      form.resetFields();
      setSelectedApi(created);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createCollectionMutation = useMutation({
    mutationFn: (v: { name: string; description?: string }) =>
      apiTestingApi.createCollection(projectId!, { name: v.name, description: v.description ?? '' }),
    onSuccess: () => {
      message.success('接口目录已创建');
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.collections(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const importMutation = useMutation({
    mutationFn: (v: { source_type: 'openapi' | 'curl' | 'postman' | 'bruno'; content: string }) =>
      apiTestingApi.importApis(projectId!, {
        source_type: v.source_type,
        content: v.content,
        conflict_strategy: 'overwrite',
      }),
    onSuccess: (res) => {
      message.success(`导入完成：新增 ${res.created}，更新 ${res.updated}`);
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;
  if (apisQuery.isPending) return <LoadingState tip="正在加载接口目录..." />;
  if (apisQuery.isError) return <ErrorState error={apisQuery.error} onRetry={apisQuery.refetch} />;

  const apis = apisQuery.data.items;
  const activeApi = apis.find((item) => item.id === selectedApi?.id) ?? (keyword ? apis[0] : selectedApi ?? apis[0]);
  const directory = buildApiDirectory(collectionsQuery.data ?? [], apis);

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="接口测试"
        subtitle="选择接口和环境，发送请求并检查响应。"
        extra={
          <Space wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setModalMode('collection')}>
              新建目录
            </Button>
            <Button icon={<ImportOutlined />} onClick={() => setModalMode('import')}>
              导入接口
            </Button>
            <Button icon={<HistoryOutlined />} onClick={() => setHistoryOpen(true)}>
              调试历史
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalMode('api')}>
              新建接口
            </Button>
          </Space>
        }
      />

      <SplitWorkspace sizes={[25, 75]} minimums={[18, 55]} label="调整接口目录宽度">
        <Card size="small" title="接口目录">
          <Input.Search
            size="small"
            allowClear
            placeholder="过滤接口名称或路径"
            onSearch={setKeyword}
            className="atp-directory-search"
          />
          {collectionsQuery.isError ? (
            <ErrorState error={collectionsQuery.error} onRetry={collectionsQuery.refetch} />
          ) : directory.length ? (
            <Tree
              className="atp-api-directory"
              key={collectionsQuery.dataUpdatedAt}
              defaultExpandAll
              blockNode
              treeData={directory}
              selectedKeys={activeApi ? [`api-${activeApi.id}`] : []}
              onSelect={([key]) => {
                const next = apis.find((item) => `api-${item.id}` === key);
                if (next) setSelectedApi(next);
              }}
            />
          ) : (
            <EmptyState description="暂无接口定义，请新建或导入" />
          )}
        </Card>

        {activeApi ? (
          <ApiRequestWorkbench
            key={activeApi.id}
            projectId={projectId}
            apiDef={activeApi}
            environments={envsQuery.data ?? []}
          />
        ) : (
          <Card size="small">
            <EmptyState description="请在左侧选择接口或点击「新建接口」开始调试" />
          </Card>
        )}
      </SplitWorkspace>

      <Modal
        title={modalMode === 'collection' ? '新建接口目录' : modalMode === 'import' ? '导入接口定义' : '新建接口'}
        open={modalMode !== null}
        onCancel={() => setModalMode(null)}
        onOk={() => form.submit()}
        confirmLoading={createApiMutation.isPending || createCollectionMutation.isPending || importMutation.isPending}
        destroyOnHidden
      >
        {modalMode === 'api' ? (
          <Form form={form} layout="vertical" onFinish={(v) => createApiMutation.mutate(v)}>
            <Form.Item name="name" label="接口名称" rules={[{ required: true, message: '请输入接口名称' }]}>
              <Input placeholder="例如：查询订单详情" />
            </Form.Item>
            <Form.Item name="method" label="请求方法" initialValue="GET">
              <Select options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))} />
            </Form.Item>
            <Form.Item name="path" label="接口路径" rules={[{ required: true, message: '请输入路径' }]}>
              <Input placeholder="/api/v1/orders/{id}" />
            </Form.Item>
            <Form.Item name="collection_id" label="所属目录">
              <Select
                allowClear
                options={(collectionsQuery.data ?? []).map((c) => ({ value: c.id, label: c.name }))}
              />
            </Form.Item>
          </Form>
        ) : modalMode === 'collection' ? (
          <Form form={form} layout="vertical" onFinish={(v) => createCollectionMutation.mutate(v)}>
            <Form.Item name="name" label="目录名称" rules={[{ required: true, message: '请输入目录名称' }]}>
              <Input placeholder="例如：交易核心域" />
            </Form.Item>
            <Form.Item name="description" label="描述">
              <Input.TextArea rows={2} />
            </Form.Item>
          </Form>
        ) : (
          <Form form={form} layout="vertical" onFinish={(v) => importMutation.mutate(v)}>
            <Form.Item name="source_type" label="来源格式" initialValue="openapi">
              <Select
                options={[
                  { value: 'openapi', label: 'OpenAPI 3.x (JSON/YAML)' },
                  { value: 'curl', label: 'cURL 命令' },
                  { value: 'postman', label: 'Postman Collection' },
                  { value: 'bruno', label: 'Bruno (.bru)' },
                ]}
              />
            </Form.Item>
            <Form.Item name="content" label="导入内容" rules={[{ required: true, message: '请粘贴导入内容' }]}>
              <Input.TextArea rows={8} placeholder="粘贴 OpenAPI JSON/YAML 或 cURL 文本" />
            </Form.Item>
          </Form>
        )}
      </Modal>

      <Drawer title="接口调试历史" open={historyOpen} onClose={() => setHistoryOpen(false)} width={720}>
        <Table
          size="small"
          rowKey="id"
          loading={historiesQuery.isFetching}
          dataSource={historiesQuery.data ?? []}
          columns={[
            { title: '方法', dataIndex: 'method', width: 75, render: (v: string) => <MethodTag method={v} /> },
            { title: '请求 URL', dataIndex: 'resolved_url', ellipsis: true },
            {
              title: '状态码',
              dataIndex: 'response_status',
              width: 85,
              render: (v: number | null) => <Tag color={v && v < 400 ? 'success' : 'error'}>{v ?? 'ERR'}</Tag>,
            },
            { title: '耗时', dataIndex: 'duration_ms', width: 85, render: (v: number) => formatDuration(v) },
            { title: '时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Drawer>
    </div>
  );
}
