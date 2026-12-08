/**
 * 接口管理页面（/workspace/api-management）：专注接口资产目录治理、批量移动/软删、导入导出与一键跳转调试。
 */
import { CopyOutlined, DownloadOutlined, FolderAddOutlined, ImportOutlined, RobotOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  apiTestingApi, type CollectionSelection, selectionToQueryParams,
} from '@/domains/api-testing/api/apiTestingApi';
import { ApiCollectionModal } from '@/domains/api-testing/components/ApiCollectionModal';
import { ApiCollectionTree } from '@/domains/api-testing/components/ApiCollectionTree';
import { ApiImportModal } from '@/domains/api-testing/components/ApiImportModal';
import { ApiLinkedCasesPanel } from '@/domains/api-testing/components/ApiLinkedCasesPanel';
import { useApiCollectionTreeData } from '@/domains/api-testing/hooks/useApiCollectionTreeData';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiCollectionOut, ApiDefinitionOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ApiManagementPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const { projectId } = useWorkspace();

  const [selection, setSelection] = useState<CollectionSelection>({ kind: 'all' });
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [methodFilter, setMethodFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [importOpen, setImportOpen] = useState(false);
  const [casesApi, setCasesApi] = useState<ApiDefinitionOut | null>(null);
  const [colModal, setColModal] = useState<{ mode: 'create' | 'edit'; target?: ApiCollectionOut; defaultParentId?: number } | null>(null);

  useEffect(() => {
    setSelection({ kind: 'all' });
    setPage(1);
    setSelectedIds([]);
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

  const saveColMut = useMutation({
    mutationFn: (v: { name: string; parent_id?: number; description?: string }) => {
      const body = { name: v.name, parent_id: v.parent_id ?? null, description: v.description ?? '' };
      return colModal?.mode === 'edit' && colModal.target
        ? apiTestingApi.updateCollection(projectId!, colModal.target.id, body)
        : apiTestingApi.createCollection(projectId!, body);
    },
    onSuccess: () => {
      message.success(colModal?.mode === 'edit' ? '接口目录已更新' : '接口目录已创建');
      setColModal(null);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteColMut = useMutation({
    mutationFn: (id: number) => apiTestingApi.deleteCollection(projectId!, id),
    onSuccess: (_, deletedId) => {
      message.success('目录已删除（下属接口已移至未分类）');
      if (selection.kind === 'collection' && selection.id === deletedId) {
        setSelection({ kind: 'all' });
        setPage(1);
      }
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchMoveMut = useMutation({
    mutationFn: (targetCollectionId: number | null) =>
      apiTestingApi.batchMoveApis(projectId!, { api_ids: selectedIds, collection_id: targetCollectionId }),
    onSuccess: (res) => {
      message.success(`批量移动完成：成功 ${res.succeeded} / 请求 ${res.requested}`);
      setSelectedIds([]);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchDeleteMut = useMutation({
    mutationFn: () => apiTestingApi.batchDeleteApis(projectId!, { api_ids: selectedIds }),
    onSuccess: (res) => {
      message.success(`批量软删完成：成功 ${res.succeeded} / 请求 ${res.requested}`);
      setSelectedIds([]);
      invalidateApiAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;
  if (apisQuery.isError) return <ErrorState error={apisQuery.error} onRetry={apisQuery.refetch} />;

  const selectedCollectionId = selection.kind === 'collection' ? selection.id : undefined;
  const aiAnalyzeUrl =
    selectedIds.length > 0
      ? `/workspace/ai/workbench?context_type=api_definition&context_ids=${selectedIds.join(',')}&recursive=0`
      : selection.kind === 'collection'
        ? `/workspace/ai/workbench?context_type=api_collection&context_ids=${selection.id}&recursive=1`
        : '/workspace/ai/workbench';

  const handleExport = async () => {
    try {
      const params = selectedIds.length > 0 ? { api_ids: selectedIds.join(',') } : selectionToQueryParams(selection);
      const blob = await apiTestingApi.exportOpenapi(projectId, params);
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
            <Button icon={<FolderAddOutlined />} onClick={() => setColModal({ mode: 'create' })}>新建目录</Button>
            <Button icon={<ImportOutlined />} onClick={() => setImportOpen(true)}>导入接口</Button>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              {selectedIds.length > 0 ? `导出选中 (${selectedIds.length})` : '导出 OpenAPI'}
            </Button>
            <Button icon={<RobotOutlined />} onClick={() => navigate(aiAnalyzeUrl)}>
              {selectedIds.length > 0 ? `用 AI 分析 (${selectedIds.length})` : selection.kind === 'collection' ? '用 AI 分析目录' : '用 AI 分析'}
            </Button>
            <Button type="primary" icon={<ThunderboltOutlined />} onClick={() => navigate('/workspace/api-testing')}>进入接口调试台</Button>
          </Space>
        }
      />

      <SplitWorkspace sizes={[24, 76]} minimums={[16, 55]} label="调整接口资产目录宽度">
        <Card size="small" title="接口目录树">
          <ApiCollectionTree
            key={projectId}
            mode="manage"
            treeNodes={treeNodes}
            selection={selection}
            totalAllApis={totalAllApis}
            uncategorizedCount={uncategorizedCount}
            loading={treeLoading}
            error={treeError}
            onRetry={refetchTree}
            onSelect={(next) => { setSelection(next); setPage(1); }}
            onCreateCollection={(parentId) => setColModal({ mode: 'create', defaultParentId: parentId })}
            onEditCollection={(id) => {
              const target = collections.find((c) => c.id === id);
              if (target) setColModal({ mode: 'edit', target });
            }}
            onDeleteCollection={(id) => deleteColMut.mutate(id)}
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
                  options={[{ value: 0, label: '项目根目录' }, ...collections.map((c) => ({ value: c.id, label: c.name }))]}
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
              current: page, pageSize, total: apisQuery.data?.total ?? 0, showSizeChanger: true,
              showTotal: (t) => `共 ${t} 个接口`,
              onChange: (nextPage, nextSize) => { setPage(nextSize !== pageSize ? 1 : nextPage); setPageSize(nextSize); },
            }}
            rowSelection={{ selectedRowKeys: selectedIds, preserveSelectedRowKeys: true, onChange: (keys) => setSelectedIds(keys.map(Number)) }}
            columns={[
              { title: '方法', dataIndex: 'method', width: 80, render: (v: string) => <MethodTag method={v} /> },
              { title: '名称', dataIndex: 'name', ellipsis: true },
              { title: '路径', dataIndex: 'path', ellipsis: true },
              { title: '版本', dataIndex: 'version', width: 65, render: (v: number) => `v${v}` },
              { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
              {
                title: '操作', width: 225, fixed: 'right',
                render: (_, r) => (
                  <Space size={2}>
                    <Button size="small" type="link" onClick={() => setCasesApi(r)}>关联用例</Button>
                    <Button size="small" type="link" onClick={() => navigate(`/workspace/api-testing?apiId=${r.id}`)}>调试</Button>
                    <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => void apiTestingApi.cloneApi(projectId, r.id).then(() => { message.success('已复制副本'); invalidateApiAssets(); })}>复制</Button>
                    <Popconfirm title="确认软删至回收站？" onConfirm={() => void apiTestingApi.deleteApi(projectId, r.id).then(() => { message.success('已移入回收站'); invalidateApiAssets(); })}>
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
        defaultParentId={colModal?.defaultParentId}
        collections={collections}
        loading={saveColMut.isPending}
        onCancel={() => setColModal(null)}
        onSubmit={(v) => saveColMut.mutate(v)}
      />
      <ApiImportModal key={selectedCollectionId ?? 'root'} projectId={projectId} open={importOpen} collections={collections} defaultCollectionId={selectedCollectionId} onClose={() => setImportOpen(false)} />
      <Drawer
        title={casesApi ? `关联用例：${casesApi.name}` : '关联用例'}
        open={Boolean(casesApi)}
        onClose={() => setCasesApi(null)}
        width={880}
        destroyOnHidden
      >
        {casesApi && <ApiLinkedCasesPanel key={casesApi.id} projectId={projectId} apiDef={casesApi} />}
      </Drawer>
    </div>
  );
}
