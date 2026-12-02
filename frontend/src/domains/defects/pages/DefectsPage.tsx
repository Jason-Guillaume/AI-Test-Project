/**
 * 缺陷管理主页面：列表筛选、状态流转、批量删除、Excel 导出、公开分享批次创建与详情抽屉。
 */
import { DownloadOutlined, PlusOutlined, ShareAltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectCreateModal } from '@/domains/defects/components/DefectCreateModal';
import { DefectDetailDrawer } from '@/domains/defects/components/DefectDetailDrawer';
import { DefectSharesTable } from '@/domains/defects/components/DefectSharesTable';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function DefectsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [keyword, setKeyword] = useState('');
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [activeDefect, setActiveDefect] = useState<DefectOut | null>(null);
  const [createOpen, setCreateOpen] = useState(false);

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

  const listQuery = useQuery({
    queryKey: queryKeys.defects.list(projectId ?? 0, { keyword, status: statusFilter }),
    queryFn: () =>
      defectsApi.list(projectId!, {
        page: 1,
        page_size: 100,
        keyword: keyword || undefined,
        status: statusFilter,
      }),
    enabled: Boolean(projectId),
  });

  const sharesQuery = useQuery({
    queryKey: queryKeys.defects.shares(projectId ?? 0),
    queryFn: () => defectsApi.listShares(projectId!),
    enabled: Boolean(projectId),
  });

  const batchDeleteMutation = useMutation({
    mutationFn: () => defectsApi.batchDelete(projectId!, selectedIds),
    onSuccess: () => {
      message.success(`已将 ${selectedIds.length} 条缺陷移入回收站`);
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const shareMutation = useMutation({
    mutationFn: () =>
      defectsApi.createShare(projectId!, {
        title: `缺陷协作分享 (${selectedIds.length} 条)`,
        defect_ids: selectedIds,
        expires_hours: 72,
        require_review_before_writeback: true,
      }),
    onSuccess: (batch) => {
      const shareUrl = `${window.location.origin}/share/defects/${batch.share_token}`;
      void navigator.clipboard.writeText(shareUrl).catch(() => undefined);
      message.success('公开分享链接已创建并尝试复制到剪贴板');
      setSelectedIds([]);
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.shares(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const handleExport = async () => {
    try {
      const blob = await defectsApi.exportExcel(projectId!);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `defects-project-${projectId}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      message.error(getErrorMessage(e, '导出失败'));
    }
  };

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="缺陷管理"
        subtitle="缺陷登记、状态流转、协作评论、批量操作、Excel 导出与外部开发只读分享闭环"
        extra={
          <Space>
            <Button icon={<DownloadOutlined />} onClick={() => void handleExport()}>
              导出 Excel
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
                  <div className="atp-toolbar">
                    <Space wrap>
                      <Input.Search allowClear placeholder="搜索缺陷编号或标题" style={{ width: 240 }} onSearch={setKeyword} />
                      <Select
                        allowClear
                        placeholder="状态筛选"
                        style={{ width: 130 }}
                        value={statusFilter}
                        onChange={setStatusFilter}
                        options={[
                          { value: '待确认', label: '待确认' },
                          { value: '已确认', label: '已确认' },
                          { value: '处理中', label: '处理中' },
                          { value: '待复测', label: '待复测' },
                          { value: '已修复', label: '已修复' },
                          { value: '已关闭', label: '已关闭' },
                          { value: '已拒绝', label: '已拒绝' },
                          { value: '重新打开', label: '重新打开' },
                        ]}
                      />
                    </Space>
                    {selectedIds.length > 0 ? (
                      <Space>
                        <Tag color="blue">已选 {selectedIds.length} 条</Tag>
                        <Button
                          size="small"
                          icon={<ShareAltOutlined />}
                          loading={shareMutation.isPending}
                          onClick={() => shareMutation.mutate()}
                        >
                          生成分享链接
                        </Button>
                        <Popconfirm title="确认将选中缺陷移入回收站？" onConfirm={() => batchDeleteMutation.mutate()}>
                          <Button size="small" danger loading={batchDeleteMutation.isPending}>
                            批量删除
                          </Button>
                        </Popconfirm>
                      </Space>
                    ) : null}
                  </div>
                  <Table
                    size="small"
                    rowKey="id"
                    loading={listQuery.isFetching}
                    dataSource={listQuery.data?.items ?? []}
                    rowSelection={{
                      selectedRowKeys: selectedIds,
                      onChange: (keys) => setSelectedIds(keys as number[]),
                    }}
                    columns={[
                      { title: '编号', dataIndex: 'defect_key', width: 115, render: (v: string) => <Tag>{v}</Tag> },
                      { title: '缺陷标题', dataIndex: 'title', ellipsis: true },
                      { title: '严重度', dataIndex: 'severity', width: 85, render: (v: string) => <StatusTag value={v} /> },
                      { title: '优先级', dataIndex: 'priority', width: 75, render: (v: string) => <StatusTag value={v} /> },
                      { title: '状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
                      { title: '创建时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                      {
                        title: '操作',
                        width: 90,
                        render: (_, r) => (
                          <Button size="small" type="link" onClick={() => setActiveDefect(r)}>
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
              children: (
                <DefectSharesTable
                  projectId={projectId}
                  items={sharesQuery.data ?? []}
                  loading={sharesQuery.isFetching}
                />
              ),
            },
          ]}
        />
      </Card>

      <DefectCreateModal projectId={projectId} open={createOpen} onClose={() => setCreateOpen(false)} />

      <DefectDetailDrawer projectId={projectId} defect={activeDefect} onClose={() => setActiveDefect(null)} />
    </div>
  );
}
