/**
 * 接口管理页面（/workspace/api-management）：专注接口资产目录治理、目录重命名/删除、批量移动/软删、导入导出与一键跳转调试。
 */
import {
  CopyOutlined, DeleteOutlined, DownloadOutlined, EditOutlined,
  FolderAddOutlined, ImportOutlined, ThunderboltOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tag, Tree } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { ApiCollectionModal } from '@/domains/api-testing/components/ApiCollectionModal';
import { ApiImportModal } from '@/domains/api-testing/components/ApiImportModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiCollectionOut, Schemas } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

function buildColNodes(nodes: Schemas['ApiCollectionTreeNode'][]): DataNode[] {
  return nodes.map((n) => ({
    key: String(n.id),
    title: `${n.name} (${n.api_count ?? 0})`,
    children: buildColNodes(n.children ?? []),
  }));
}

export function ApiManagementPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [collectionId, setCollectionId] = useState<number | undefined>(undefined);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [methodFilter, setMethodFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [importOpen, setImportOpen] = useState(false);
  const [colModal, setColModal] = useState<{ mode: 'create' | 'edit'; target?: ApiCollectionOut } | null>(null);

  const collectionsQuery = useQuery({
    queryKey: queryKeys.apiTesting.collections(projectId ?? 0),
    queryFn: () => apiTestingApi.listCollections(projectId!),
    enabled: Boolean(projectId),
  });
  const treeQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'api-collections-tree'],
    queryFn: () => apiTestingApi.getCollectionTree(projectId!),
    enabled: Boolean(projectId),
  });
  const apisQuery = useQuery({
    queryKey: queryKeys.apiTesting.apis(projectId ?? 0, { page, pageSize, keyword, method: methodFilter, collectionId }),
    queryFn: () =>
      apiTestingApi.listApis(projectId!, {
        page, page_size: pageSize, keyword: keyword || undefined, method: methodFilter, collection_id: collectionId,
      }),
    enabled: Boolean(projectId),
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-collections-tree'] });
    void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.collections(projectId!) });
  };

  const saveColMut = useMutation({
    mutationFn: (v: { name: string; parent_id?: number; description?: string }) =>
      colModal?.mode === 'edit' && colModal.target
        ? apiTestingApi.updateCollection(projectId!, colModal.target.id, { name: v.name, parent_id: v.parent_id ?? null, description: v.description ?? '' })
        : apiTestingApi.createCollection(projectId!, { name: v.name, parent_id: v.parent_id ?? null, description: v.description ?? '' }),
    onSuccess: () => {
      message.success(colModal?.mode === 'edit' ? '接口目录已更新' : '接口目录已创建');
      setColModal(null);
      refresh();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteColMut = useMutation({
    mutationFn: (id: number) => apiTestingApi.deleteCollection(projectId!, id),
    onSuccess: () => {
      message.success('目录已删除（下属接口已移至根目录）');
      setCollectionId(undefined);
      refresh();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchMoveMut = useMutation({
    mutationFn: (targetCollectionId: number | null) =>
      apiTestingApi.batchMoveApis(projectId!, { api_ids: selectedIds, collection_id: targetCollectionId }),
    onSuccess: (res) => {
      message.success(`批量移动完成：成功 ${res.succeeded} / 请求 ${res.requested}`);
      setSelectedIds([]);
      refresh();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchDeleteMut = useMutation({
    mutationFn: () => apiTestingApi.batchDeleteApis(projectId!, { api_ids: selectedIds }),
    onSuccess: (res) => {
      message.success(`批量软删完成：成功 ${res.succeeded} / 请求 ${res.requested}`);
      setSelectedIds([]);
      refresh();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const treeData = useMemo<DataNode[]>(
    () => [{ key: 'all', title: `全部接口 (${apisQuery.data?.total ?? 0})`, children: buildColNodes(treeQuery.data ?? []) }],
    [treeQuery.data, apisQuery.data?.total],
  );

  if (!projectId) return <ProjectRequiredState />;
  if (apisQuery.isError) return <ErrorState error={apisQuery.error} onRetry={apisQuery.refetch} />;

  const activeCol = (collectionsQuery.data ?? []).find((c) => c.id === collectionId);

  const handleExport = async () => {
    try {
      const blob = await apiTestingApi.exportOpenapi(projectId, {
        collection_id: selectedIds.length > 0 ? undefined : collectionId,
        api_ids: selectedIds.length > 0 ? selectedIds.join(',') : undefined,
      });
      downloadBlob(blob, `project_${projectId}_apis_openapi.json`);
      message.success('OpenAPI 集合导出成功');
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="接口管理"
        subtitle="集中维护接口资产目录、批量归类移动、软删除与 OpenAPI 导入导出；点击接口可一键进入请求调试台。"
        extra={
          <Space wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setColModal({ mode: 'create' })}>
              新建目录
            </Button>
            <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>导入接口</Button>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              {selectedIds.length > 0 ? `导出选中 (${selectedIds.length})` : '导出 OpenAPI'}
            </Button>
            <Button type="primary" icon={<ThunderboltOutlined />} onClick={() => navigate('/workspace/api-testing')}>
              进入接口调试台
            </Button>
          </Space>
        }
      />

      <SplitWorkspace sizes={[24, 76]} minimums={[16, 55]} label="调整接口资产目录宽度">
        <Card
          size="small"
          title="接口目录树"
          extra={
            activeCol && (
              <Space size={2}>
                <Button
                  size="small"
                  type="text"
                  icon={<EditOutlined />}
                  onClick={() => setColModal({ mode: 'edit', target: activeCol })}
                />
                <Popconfirm title={`确认删除目录「${activeCol.name}」？下属接口不会丢失。`} onConfirm={() => deleteColMut.mutate(activeCol.id)}>
                  <Button size="small" type="text" danger icon={<DeleteOutlined />} />
                </Popconfirm>
              </Space>
            )
          }
        >
          <Tree
            defaultExpandAll
            blockNode
            treeData={treeData}
            selectedKeys={[collectionId ? String(collectionId) : 'all']}
            onSelect={([k]) => {
              const str = String(k ?? 'all');
              setCollectionId(str === 'all' ? undefined : Number(str));
              setPage(1);
            }}
          />
        </Card>

        <Card size="small">
          <div className="atp-toolbar">
            <Space wrap>
              <Input.Search allowClear placeholder="搜索接口名称或路径" style={{ width: 230 }} onSearch={(v) => { setKeyword(v); setPage(1); }} />
              <Select
                allowClear
                placeholder="HTTP 方法"
                style={{ width: 115 }}
                value={methodFilter}
                onChange={(v) => { setMethodFilter(v); setPage(1); }}
                options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))}
              />
            </Space>
            {selectedIds.length > 0 && (
              <Space wrap>
                <Tag color="blue">跨页已选 {selectedIds.length} 项</Tag>
                <Select
                  size="small"
                  placeholder="批量移至目录..."
                  style={{ width: 150 }}
                  value={null}
                  onChange={(val) => batchMoveMut.mutate(val === 0 ? null : val)}
                  options={[{ value: 0, label: '项目根目录' }, ...(collectionsQuery.data ?? []).map((c) => ({ value: c.id, label: c.name }))]}
                />
                <Popconfirm title={`确认将选中的 ${selectedIds.length} 个接口软删除至回收站？`} onConfirm={() => batchDeleteMut.mutate()}>
                  <Button size="small" danger loading={batchDeleteMut.isPending}>批量软删</Button>
                </Popconfirm>
              </Space>
            )}
          </div>
          <Table
            size="small"
            rowKey="id"
            loading={apisQuery.isFetching}
            dataSource={apisQuery.data?.items ?? []}
            scroll={{ x: 800 }}
            pagination={{
              current: page,
              pageSize,
              total: apisQuery.data?.total ?? 0,
              showSizeChanger: true,
              showTotal: (t) => `共 ${t} 个接口`,
              onChange: (nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); },
            }}
            rowSelection={{
              selectedRowKeys: selectedIds,
              preserveSelectedRowKeys: true,
              onChange: (keys) => setSelectedIds(keys as number[]),
            }}
            columns={[
              { title: '方法', dataIndex: 'method', width: 80, render: (v: string) => <MethodTag method={v} /> },
              { title: '名称', dataIndex: 'name', ellipsis: true },
              { title: '路径', dataIndex: 'path', ellipsis: true },
              { title: '版本', dataIndex: 'version', width: 65, render: (v: number) => `v${v}` },
              { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
              {
                title: '操作',
                width: 175,
                fixed: 'right',
                render: (_, r) => (
                  <Space size={2}>
                    <Button size="small" type="link" onClick={() => navigate(`/workspace/api-testing?apiId=${r.id}`)}>调试</Button>
                    <Button
                      size="small"
                      type="link"
                      icon={<CopyOutlined />}
                      onClick={() => void apiTestingApi.cloneApi(projectId, r.id).then(() => { message.success('已复制副本'); refresh(); })}
                    >
                      复制
                    </Button>
                    <Popconfirm
                      title="确认软删至回收站？"
                      onConfirm={() => void apiTestingApi.deleteApi(projectId, r.id).then(() => { message.success('已移入回收站'); refresh(); })}
                    >
                      <Button size="small" type="link" danger>删除</Button>
                    </Popconfirm>
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </SplitWorkspace>

      <ApiCollectionModal
        open={Boolean(colModal)}
        mode={colModal?.mode ?? 'create'}
        target={colModal?.target}
        collections={collectionsQuery.data ?? []}
        loading={saveColMut.isPending}
        onCancel={() => setColModal(null)}
        onSubmit={(v) => saveColMut.mutate(v)}
      />

      <ApiImportModal projectId={projectId} open={importOpen} collections={collectionsQuery.data ?? []} defaultCollectionId={collectionId} onClose={() => setImportOpen(false)} />
    </div>
  );
}
