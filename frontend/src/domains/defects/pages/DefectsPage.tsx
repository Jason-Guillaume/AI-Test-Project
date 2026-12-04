/**
 * 缺陷管理主页面：服务端分页筛选排序、跨页批量更新/删除、按范围 Excel 导出、分享配置与外部反馈审核回写。
 */
import { DownloadOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Space, Table, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectCreateModal } from '@/domains/defects/components/DefectCreateModal';
import { DefectDetailDrawer } from '@/domains/defects/components/DefectDetailDrawer';
import { DefectFilterToolbar } from '@/domains/defects/components/DefectFilterToolbar';
import { DefectShareModal } from '@/domains/defects/components/DefectShareModal';
import { DefectSharesTable } from '@/domains/defects/components/DefectSharesTable';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut, Schemas } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { downloadBlob } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DefectsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [sortBy, setSortBy] = useState('id');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');
  const [keyword, setKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [severityFilter, setSeverityFilter] = useState<string | undefined>(undefined);
  const [priorityFilter, setPriorityFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [activeDefectId, setActiveDefectId] = useState<number | null>(null);
  const [activeDefectSnapshot, setActiveDefectSnapshot] = useState<DefectOut | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    setPage(1);
    setSelectedIds([]);
    setActiveDefectId(null);
    setActiveDefectSnapshot(null);
  }, [projectId]);

  const listQuery = useQuery({
    queryKey: queryKeys.defects.list(projectId ?? 0, {
      page, pageSize, sortBy, sortOrder, keyword, status: statusFilter, severity: severityFilter, priority: priorityFilter,
    }),
    queryFn: () =>
      defectsApi.list(projectId!, {
        page,
        page_size: pageSize,
        keyword: keyword || undefined,
        status: statusFilter,
        severity: severityFilter,
        priority: priorityFilter,
        sort_by: sortBy,
        sort_order: sortOrder,
      }),
    enabled: Boolean(projectId),
  });

  useEffect(() => {
    const total = listQuery.data?.total ?? 0;
    const maxPage = Math.max(1, Math.ceil(total / pageSize));
    if (page > maxPage) setPage(maxPage);
  }, [listQuery.data?.total, page, pageSize]);

  const activeDefect =
    (listQuery.data?.items ?? []).find((d) => d.id === activeDefectId) ??
    (activeDefectId === activeDefectSnapshot?.id ? activeDefectSnapshot : null);

  useRegisterPageContext(
    {
      resource_type: 'defect',
      resource_ids: activeDefect ? [activeDefect.id] : [],
      selected_resource_ids: selectedIds,
      allowed_actions: ['read', 'propose_draft'],
      summary: selectedIds.length > 0 ? `已选中 ${selectedIds.length} 条缺陷` : '缺陷管理列表',
    },
    [activeDefect?.id, selectedIds],
  );

  const sharesQuery = useQuery({
    queryKey: queryKeys.defects.shares(projectId ?? 0),
    queryFn: () => defectsApi.listShares(projectId!),
    enabled: Boolean(projectId),
  });

  const batchDeleteMutation = useMutation({
    mutationFn: () => defectsApi.batchDelete(projectId!, selectedIds),
    onSuccess: (res: { affected?: number; deleted?: number }) => {
      const cnt = res?.deleted ?? res?.affected ?? selectedIds.length;
      message.success(`批量删除完成：实际移入回收站 ${cnt} 条`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchStatusMutation = useMutation({
    mutationFn: (nextStatus: NonNullable<Schemas['DefectBatchUpdateRequest']['status']>) =>
      defectsApi.batchUpdate(projectId!, { defect_ids: selectedIds, status: nextStatus, comment: '批量更新状态' }),
    onSuccess: (res: { updated?: number; affected?: number }) => {
      const cnt = res?.updated ?? res?.affected ?? selectedIds.length;
      message.success(`批量更新状态完成：实际更新 ${cnt} 条`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleExport = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const params =
        selectedIds.length > 0
          ? { defect_ids: selectedIds.join(',') }
          : { status: statusFilter, severity: severityFilter, priority: priorityFilter, keyword: keyword || undefined };
      const blob = await defectsApi.exportExcel(projectId!, params);
      downloadBlob(blob, `defects-project-${projectId}.xlsx`);
      message.success(selectedIds.length > 0 ? `已导出选中的 ${selectedIds.length} 条缺陷` : '缺陷 Excel 导出成功');
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    } finally {
      setExporting(false);
    }
  };

  if (!projectId) return <ProjectRequiredState />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="缺陷管理"
        subtitle="服务端分页检索与排序、全字段编辑、按范围导出与外部反馈审核回写闭环"
        extra={
          <Space>
            <Button icon={<DownloadOutlined />} loading={exporting} onClick={() => void handleExport()}>
              {selectedIds.length > 0 ? `导出选中 (${selectedIds.length})` : '导出当前筛选 Excel'}
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建缺陷
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'list',
              label: `缺陷列表 (${listQuery.data?.total ?? 0})`,
              children: (
                <>
                  <DefectFilterToolbar
                    statusFilter={statusFilter}
                    severityFilter={severityFilter}
                    priorityFilter={priorityFilter}
                    selectedCount={selectedIds.length}
                    batchDeleteLoading={batchDeleteMutation.isPending}
                    onSearch={(val) => { setKeyword(val); setPage(1); }}
                    onStatusChange={(v) => { setStatusFilter(v); setPage(1); }}
                    onSeverityChange={(v) => { setSeverityFilter(v); setPage(1); }}
                    onPriorityChange={(v) => { setPriorityFilter(v); setPage(1); }}
                    onClearSelection={() => setSelectedIds([])}
                    onBatchStatus={(nextStatus) =>
                      batchStatusMutation.mutate(nextStatus as NonNullable<Schemas['DefectBatchUpdateRequest']['status']>)
                    }
                    onOpenShare={() => setShareOpen(true)}
                    onBatchDelete={() => batchDeleteMutation.mutate()}
                  />
                  <Table
                    size="small"
                    rowKey="id"
                    loading={listQuery.isFetching}
                    dataSource={listQuery.data?.items ?? []}
                    scroll={{ x: 820 }}
                    pagination={{
                      current: page,
                      pageSize,
                      total: listQuery.data?.total ?? 0,
                      showSizeChanger: true,
                      pageSizeOptions: [10, 20, 50, 100],
                      showTotal: (t) => `共 ${t} 条缺陷`,
                      onChange: (nextPage, nextSize) => {
                        setPage(nextSize !== pageSize ? 1 : nextPage);
                        setPageSize(nextSize);
                      },
                    }}
                    onChange={(_, __, sorter) => {
                      if (!Array.isArray(sorter) && sorter.field && sorter.order) {
                        setSortBy(String(sorter.field));
                        setSortOrder(sorter.order === 'ascend' ? 'asc' : 'desc');
                        setPage(1);
                      }
                    }}
                    rowSelection={{
                      selectedRowKeys: selectedIds,
                      preserveSelectedRowKeys: true,
                      onChange: (keys) => setSelectedIds(keys as number[]),
                    }}
                    columns={[
                      { title: '编号', dataIndex: 'defect_key', width: 115, render: (v: string) => <Tag>{v}</Tag> },
                      { title: '缺陷标题', dataIndex: 'title', ellipsis: true, sorter: true },
                      { title: '严重度', dataIndex: 'severity', width: 90, sorter: true, render: (v: string) => <StatusTag value={v} /> },
                      { title: '优先级', dataIndex: 'priority', width: 80, sorter: true, render: (v: string) => <StatusTag value={v} /> },
                      { title: '状态', dataIndex: 'status', width: 95, sorter: true, render: (v: string) => <StatusTag value={v} /> },
                      { title: '创建时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                      {
                        title: '操作',
                        width: 90,
                        fixed: 'right',
                        render: (_, r) => (
                          <Button
                            size="small"
                            type="link"
                            onClick={() => {
                              setActiveDefectId(r.id);
                              setActiveDefectSnapshot(r);
                            }}
                          >
                            详情
                          </Button>
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
            {
              key: 'shares',
              label: `公开分享批次 (${sharesQuery.data?.length ?? 0})`,
              children: <DefectSharesTable projectId={projectId} items={sharesQuery.data ?? []} loading={sharesQuery.isFetching} />,
            },
          ]}
        />
      </Card>

      <DefectCreateModal projectId={projectId} open={createOpen} onClose={() => setCreateOpen(false)} />
      <DefectShareModal
        projectId={projectId}
        selectedIds={selectedIds}
        open={shareOpen}
        onClose={() => setShareOpen(false)}
        onShared={() => setSelectedIds([])}
      />
      <DefectDetailDrawer
        projectId={projectId}
        defect={activeDefect}
        onClose={() => {
          setActiveDefectId(null);
          setActiveDefectSnapshot(null);
        }}
      />
    </div>
  );
}
