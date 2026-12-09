/**
 * Web UI 自动化资产管理列表标签页：
 * 支持服务端分页、关键字与归档筛选、新建/编辑、复制、归档/恢复、关联用例、查看证据历史及直接加载执行。
 */
import {
  CopyOutlined,
  EditOutlined,
  HistoryOutlined,
  InboxOutlined,
  LinkOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  RollbackOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Input, Popconfirm, Space, Switch, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { webTestingApi, type WebUiAssetOut } from '../api/webTestingApi';
import { WebAssetEditorModal } from './WebAssetEditorModal';
import { WebAssetLinksAndRunsDrawer } from './WebAssetLinksAndRunsDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { WebAuthProfileOut, WebPageObjectOut } from '@/shared/api/types';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

interface WebAssetsTabProps {
  projectId: number;
  pageObjects: WebPageObjectOut[];
  authProfiles: WebAuthProfileOut[];
  onLoadIntoRunner: (asset: WebUiAssetOut) => void;
}

export function WebAssetsTab({
  projectId, pageObjects, authProfiles, onLoadIntoRunner,
}: WebAssetsTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [keyword, setKeyword] = useState('');
  const [includeArchived, setIncludeArchived] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(15);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingAsset, setEditingAsset] = useState<WebUiAssetOut | null>(null);
  const [drawerAsset, setDrawerAsset] = useState<WebUiAssetOut | null>(null);
  const [drawerTab, setDrawerTab] = useState<'links' | 'runs'>('links');

  const queryParams = { page, page_size: pageSize, keyword: keyword.trim() || undefined, include_archived: includeArchived };
  const assetsQuery = useQuery({
    queryKey: queryKeys.webTesting.assets(projectId, queryParams),
    queryFn: () => webTestingApi.listAssets(projectId, queryParams),
  });

  const invalidateAssets = () =>
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'web-assets'] });

  const cloneMutation = useMutation({
    mutationFn: (assetId: number) => webTestingApi.cloneAsset(projectId, assetId),
    onSuccess: (cloned) => { message.success(`已复制资产「${cloned.name}」`); invalidateAssets(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const archiveMutation = useMutation({
    mutationFn: (asset: WebUiAssetOut) =>
      asset.is_archived ? webTestingApi.restoreAsset(projectId, asset.id) : webTestingApi.archiveAsset(projectId, asset.id),
    onSuccess: (updated) => {
      message.success(updated.is_archived ? `资产「${updated.name}」已归档` : `资产「${updated.name}」已恢复`);
      invalidateAssets();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const openCreate = () => { setEditingAsset(null); setEditorOpen(true); };
  const openEdit = (asset: WebUiAssetOut) => { setEditingAsset(asset); setEditorOpen(true); };

  if (assetsQuery.isPending) return <LoadingState tip="正在加载 Web UI 自动化资产…" />;
  if (assetsQuery.isError) return <ErrorState error={assetsQuery.error} onRetry={assetsQuery.refetch} />;

  const items = assetsQuery.data?.items ?? [];

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <div className="atp-toolbar" style={{ marginBottom: 0 }}>
        <Space wrap size={10}>
          <Input.Search
            allowClear
            placeholder="按名称/描述/URL 搜索资产"
            style={{ width: 260 }}
            value={keyword}
            onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
            onSearch={() => setPage(1)}
          />
          <Space size={6}>
            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>显示已归档</Typography.Text>
            <Switch size="small" checked={includeArchived} onChange={(v) => { setIncludeArchived(v); setPage(1); }} />
          </Space>
        </Space>
        <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建 UI 资产</Button>
      </div>

      {items.length === 0 ? (
        <EmptyState
          description="暂无 Web UI 自动化资产，点击右上角创建可复用的步骤资产"
          action={<Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>新建 UI 资产</Button>}
        />
      ) : (
        <Table<WebUiAssetOut>
          size="small"
          rowKey="id"
          loading={assetsQuery.isFetching}
          dataSource={items}
          pagination={{
            current: page,
            pageSize,
            total: assetsQuery.data?.total ?? 0,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 项 UI 资产`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps); },
          }}
          columns={[
            {
              title: '资产名称',
              dataIndex: 'name',
              render: (v: string, row) => (
                <Space size={6}>
                  <Button type="link" style={{ padding: 0 }} onClick={() => openEdit(row)}>{v}</Button>
                  <Tag style={{ margin: 0 }}>v{row.version}</Tag>
                  {row.is_archived ? <Tag color="default" style={{ margin: 0 }}>已归档</Tag> : null}
                </Space>
              ),
            },
            { title: '起始 URL', dataIndex: 'start_url', ellipsis: true, render: (v: string) => v || '—' },
            { title: '步骤数', width: 74, render: (_, r) => <Tag color="blue">{(r.steps_json ?? []).length}</Tag> },
            { title: '页面对象', width: 84, render: (_, r) => <Tag>{(r.page_object_ids ?? []).length}</Tag> },
            { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              width: 310,
              render: (_, row) => (
                <Space size={2} wrap>
                  <Button size="small" type="link" icon={<PlayCircleOutlined />} disabled={row.is_archived} onClick={() => onLoadIntoRunner(row)}>执行</Button>
                  <Button size="small" type="link" icon={<EditOutlined />} disabled={row.is_archived} onClick={() => openEdit(row)}>编辑</Button>
                  <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => { setDrawerTab('links'); setDrawerAsset(row); }}>用例</Button>
                  <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => { setDrawerTab('runs'); setDrawerAsset(row); }}>历史</Button>
                  <Button size="small" type="link" icon={<CopyOutlined />} loading={cloneMutation.isPending} onClick={() => cloneMutation.mutate(row.id)}>复制</Button>
                  <Popconfirm
                    title={row.is_archived ? '确认恢复该 UI 资产？' : '确认归档该 UI 资产？（保留历史证据）'}
                    onConfirm={() => archiveMutation.mutate(row)}
                  >
                    <Button size="small" type="link" danger={!row.is_archived} icon={row.is_archived ? <RollbackOutlined /> : <InboxOutlined />}>
                      {row.is_archived ? '恢复' : '归档'}
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      )}

      <WebAssetEditorModal
        open={editorOpen}
        projectId={projectId}
        editingAsset={editingAsset}
        pageObjects={pageObjects}
        authProfiles={authProfiles}
        onCancel={() => { setEditorOpen(false); setEditingAsset(null); }}
        onSuccess={() => { setEditorOpen(false); setEditingAsset(null); invalidateAssets(); }}
      />

      <WebAssetLinksAndRunsDrawer
        key={drawerAsset ? `${drawerAsset.id}-${drawerTab}` : 'closed'}
        projectId={projectId}
        asset={drawerAsset}
        initialTab={drawerTab}
        onClose={() => setDrawerAsset(null)}
        onRunAsset={(a) => { setDrawerAsset(null); onLoadIntoRunner(a); }}
      />
    </Space>
  );
}
