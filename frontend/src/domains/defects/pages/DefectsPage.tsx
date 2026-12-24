/**
 * 缺陷管理主页面：按缺陷归类分栏浏览、服务端分页筛选排序、禅道风格新建缺陷、飞书推送/受控分享与外部反馈审核回写。
 */
import { DownloadOutlined, PlusOutlined, SettingOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Alert, Button, Card, Segmented, Space, Table, Tabs } from 'antd';
import { useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { buildDefectColumns } from '@/domains/defects/components/defectColumns';
import { DefectCreateModal } from '@/domains/defects/components/DefectCreateModal';
import { DefectDetailDrawer } from '@/domains/defects/components/DefectDetailDrawer';
import { DefectFilterToolbar } from '@/domains/defects/components/DefectFilterToolbar';
import { DefectShareModal } from '@/domains/defects/components/DefectShareModal';
import { DefectSharesTable } from '@/domains/defects/components/DefectSharesTable';
import { DEFECT_CATEGORY_OPTIONS, type DefectCategory } from '@/domains/defects/constants/defectOptions';
import { FeishuChannelModal } from '@/domains/pipelines/components/FeishuChannelModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut, Schemas } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { downloadBlob } from '@/shared/lib/fileDownload';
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
  const [categoryFilter, setCategoryFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [shareIds, setShareIds] = useState<number[]>([]);
  const [activeDefectId, setActiveDefectId] = useState<number | null>(null);
  const [activeDefectSnapshot, setActiveDefectSnapshot] = useState<DefectOut | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [shareOpen, setShareOpen] = useState(false);
  const [channelModalOpen, setChannelModalOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [selectAllLoading, setSelectAllLoading] = useState(false);

  const resetFiltersAndPage = (next?: () => void) => {
    next?.();
    setPage(1);
    setSelectedIds([]);
  };

  useEffect(() => {
    setPage(1);
    setSelectedIds([]);
    setShareIds([]);
    setActiveDefectId(null);
    setActiveDefectSnapshot(null);
  }, [projectId]);

  const listQuery = useQuery({
    queryKey: queryKeys.defects.list(projectId ?? 0, {
      page, pageSize, sortBy, sortOrder, keyword,
      status: statusFilter, severity: severityFilter, priority: priorityFilter, category: categoryFilter,
    }),
    queryFn: () =>
      defectsApi.list(projectId!, {
        page, page_size: pageSize, keyword: keyword || undefined,
        status: statusFilter, severity: severityFilter, priority: priorityFilter, category: categoryFilter,
        sort_by: sortBy, sort_order: sortOrder,
      }),
    enabled: Boolean(projectId),
  });

  useEffect(() => {
    const maxPage = Math.max(1, Math.ceil((listQuery.data?.total ?? 0) / pageSize));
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
      message.success(`批量删除完成：实际移入回收站 ${res?.deleted ?? res?.affected ?? selectedIds.length} 条`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const batchStatusMutation = useMutation({
    mutationFn: (nextStatus: NonNullable<Schemas['DefectBatchUpdateRequest']['status']>) =>
      defectsApi.batchUpdate(projectId!, { defect_ids: selectedIds, status: nextStatus, comment: '批量更新状态' }),
    onSuccess: (res: { updated?: number; affected?: number }) => {
      message.success(`批量更新状态完成：实际更新 ${res?.updated ?? res?.affected ?? selectedIds.length} 条`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const openShareModal = (ids: number[]) => {
    if (ids.length > 100) {
      message.warning(`单次飞书推送/分享最多支持 100 条缺陷（当前已选 ${ids.length} 条），请先缩小筛选范围`);
      return;
    }
    setShareIds(ids);
    setShareOpen(true);
  };

  const handleSelectAllFiltered = async () => {
    if (!projectId || selectAllLoading) return;
    setSelectAllLoading(true);
    try {
      const res = await defectsApi.listAllMatchingIds(
        projectId,
        { keyword: keyword || undefined, status: statusFilter, severity: severityFilter, priority: priorityFilter, category: categoryFilter },
        200,
      );
      setSelectedIds(res.ids);
      message.success(
        res.truncated
          ? `已跨页选中前 ${res.ids.length} 条（筛选共 ${res.total} 条，已达单次批量上限）`
          : `已跨页全选全部 ${res.ids.length} 条缺陷`,
      );
    } catch (e) {
      message.error(getErrorMessage(e, '全选失败'));
    } finally {
      setSelectAllLoading(false);
    }
  };

  const totalCount = listQuery.data?.total ?? 0;
  const pageIds = (listQuery.data?.items ?? []).map((d) => d.id);

  const handleExport = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const params = selectedIds.length > 0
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
        subtitle="禅道风格缺陷登记与分栏检索、飞书机器人推送、受控公开分享与外部反馈审核闭环"
        extra={
          <Space>
            <Button icon={<SettingOutlined />} onClick={() => setChannelModalOpen(true)}>
              配置飞书渠道
            </Button>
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
                  <Segmented
                    style={{ marginBottom: 12 }}
                    value={categoryFilter ?? 'ALL'}
                    onChange={(val) => resetFiltersAndPage(() => setCategoryFilter(val === 'ALL' ? undefined : String(val)))}
                    options={[
                      { value: 'ALL', label: '全部归类' },
                      ...DEFECT_CATEGORY_OPTIONS.map(({ value, label }) => ({ value, label })),
                    ]}
                  />
                  <DefectFilterToolbar
                    statusFilter={statusFilter}
                    severityFilter={severityFilter}
                    priorityFilter={priorityFilter}
                    categoryFilter={categoryFilter}
                    selectedCount={selectedIds.length}
                    batchDeleteLoading={batchDeleteMutation.isPending}
                    onSearch={(val) => resetFiltersAndPage(() => setKeyword(val))}
                    onStatusChange={(v) => resetFiltersAndPage(() => setStatusFilter(v))}
                    onSeverityChange={(v) => resetFiltersAndPage(() => setSeverityFilter(v))}
                    onPriorityChange={(v) => resetFiltersAndPage(() => setPriorityFilter(v))}
                    onCategoryChange={(v) => resetFiltersAndPage(() => setCategoryFilter(v))}
                    onClearSelection={() => setSelectedIds([])}
                    onBatchStatus={(nextStatus) =>
                      batchStatusMutation.mutate(nextStatus as NonNullable<Schemas['DefectBatchUpdateRequest']['status']>)
                    }
                    onOpenShare={() => openShareModal(selectedIds)}
                    onBatchDelete={() => batchDeleteMutation.mutate()}
                  />
                  {selectedIds.length > 0 && totalCount > 0 && (
                    <Alert
                      type="info"
                      showIcon
                      style={{ marginBottom: 10 }}
                      message={
                        <Space wrap size={8}>
                          <span>
                            {selectedIds.length >= totalCount
                              ? `已跨页选中全部 ${selectedIds.length} 条符合当前筛选的缺陷`
                              : `已选中 ${selectedIds.length} 条缺陷（当前筛选共 ${totalCount} 条）`}
                          </span>
                          {selectedIds.length < totalCount && (
                            <Button
                              size="small"
                              type="link"
                              loading={selectAllLoading}
                              style={{ padding: 0, height: 'auto' }}
                              onClick={() => void handleSelectAllFiltered()}
                            >
                              跨页全选全部 {Math.min(totalCount, 200)} 条
                            </Button>
                          )}
                          <Button
                            size="small"
                            type="link"
                            style={{ padding: 0, height: 'auto' }}
                            onClick={() => setSelectedIds([])}
                          >
                            清空选择
                          </Button>
                        </Space>
                      }
                    />
                  )}
                  <Table
                    size="small"
                    rowKey="id"
                    loading={listQuery.isFetching}
                    dataSource={listQuery.data?.items ?? []}
                    scroll={{ x: 1180 }}
                    pagination={{
                      current: page, pageSize, total: totalCount,
                      showSizeChanger: true, pageSizeOptions: [10, 20, 50, 100],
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
                      selections: [
                        {
                          key: 'page',
                          text: '选择当前页',
                          onSelect: () => setSelectedIds((prev) => Array.from(new Set([...prev, ...pageIds]))),
                        },
                        {
                          key: 'invert-page',
                          text: '反选当前页',
                          onSelect: () =>
                            setSelectedIds((prev) => {
                              const set = new Set(prev);
                              for (const id of pageIds) {
                                if (set.has(id)) set.delete(id);
                                else set.add(id);
                              }
                              return Array.from(set);
                            }),
                        },
                        {
                          key: 'all-filtered',
                          text: `跨页全选全部 (${Math.min(totalCount, 200)} 条)`,
                          onSelect: () => void handleSelectAllFiltered(),
                        },
                        {
                          key: 'clear-all',
                          text: '清空全部选择',
                          onSelect: () => setSelectedIds([]),
                        },
                      ],
                    }}
                    columns={buildDefectColumns(
                      (r) => {
                        setActiveDefectId(r.id);
                        setActiveDefectSnapshot(r);
                      },
                      (id) => openShareModal([id]),
                    )}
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

      <DefectCreateModal
        projectId={projectId}
        open={createOpen}
        defaultCategory={(categoryFilter as DefectCategory | undefined) ?? 'functional'}
        onClose={() => setCreateOpen(false)}
        onCreatedAndShare={(created) => openShareModal([created.id])}
      />
      <DefectShareModal
        projectId={projectId}
        selectedIds={shareIds}
        open={shareOpen}
        onClose={() => setShareOpen(false)}
        onShared={() => setSelectedIds([])}
      />
      <FeishuChannelModal
        projectId={projectId}
        open={channelModalOpen}
        defaultSubscribedEvents={['defect_shared', 'defect_status_changed']}
        onClose={() => setChannelModalOpen(false)}
      />
      <DefectDetailDrawer
        projectId={projectId}
        defect={activeDefect}
        onClose={() => { setActiveDefectId(null); setActiveDefectSnapshot(null); }}
        onShareDefect={(id) => openShareModal([id])}
      />
    </div>
  );
}
