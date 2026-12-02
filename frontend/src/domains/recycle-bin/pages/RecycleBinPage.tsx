/**
 * 项目统一回收站页面（/workspace/recycle-bin）：
 * 对接统一 /projects/{pid}/recycle-bin（软删除记录、冲突策略恢复、永久删除审批）与已归档测试用例恢复。
 */
import { DeleteOutlined, UndoOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Input, Popconfirm, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface RecycleRecordRow {
  id: number;
  resource_type: string;
  resource_id: number;
  resource_name: string;
  status: string;
  delete_reason: string;
  deleted_at: string;
}

interface PurgeApprovalRow {
  id: number;
  record_id: number;
  resource_type: string;
  resource_name: string;
  status: string;
  reason: string;
  created_at: string;
}

export function RecycleBinPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [resourceType, setResourceType] = useState<string | undefined>(undefined);
  const [keyword, setKeyword] = useState('');
  const [conflictStrategy, setConflictStrategy] = useState<'rename' | 'reject'>('rename');
  const [selectedIds, setSelectedIds] = useState<number[]>([]);

  const recycleQuery = useQuery({
    queryKey: ['project', projectId, 'unified-recycle-bin', resourceType, keyword],
    queryFn: async () => {
      const resp = await httpClient.get<{ items: RecycleRecordRow[]; total: number }>(
        `/projects/${projectId}/recycle-bin`,
        { params: { page: 1, page_size: 100, resource_type: resourceType, keyword: keyword || undefined } },
      );
      return resp.data;
    },
    enabled: Boolean(projectId),
  });

  const typesQuery = useQuery({
    queryKey: ['project', projectId, 'recycle-types'],
    queryFn: async () => (await httpClient.get<string[]>(`/projects/${projectId}/recycle-bin/resource-types`)).data,
    enabled: Boolean(projectId),
  });

  const approvalsQuery = useQuery({
    queryKey: ['project', projectId, 'recycle-purge-approvals'],
    queryFn: async () => (await httpClient.get<PurgeApprovalRow[]>(`/projects/${projectId}/recycle-bin/purge-approvals`)).data,
    enabled: Boolean(projectId),
  });

  const archivedCasesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId ?? 0, { include_archived: true }),
    queryFn: () => testManagementApi.listCases(projectId!, { page: 1, page_size: 100, include_archived: true }),
    enabled: Boolean(projectId),
    select: (data) => data.items.filter((c) => Boolean(c.archived_at)),
  });

  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'unified-recycle-bin'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'recycle-purge-approvals'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
  };

  const restoreUnified = useMutation({
    mutationFn: (recordIds: number[]) =>
      httpClient.post(`/projects/${projectId}/recycle-bin/batch-restore`, {
        record_ids: recordIds,
        conflict_strategy: conflictStrategy,
      }),
    onSuccess: () => {
      message.success('选中记录已按冲突策略恢复');
      setSelectedIds([]);
      refreshAll();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const requestPurge = useMutation({
    mutationFn: (recordId: number) =>
      httpClient.post(`/projects/${projectId}/recycle-bin/${recordId}/purge-request`, {
        reason: '项目回收站申请彻底清理',
      }),
    onSuccess: () => {
      message.success('已提交永久删除审批申请，待项目维护者/管理员审批');
      refreshAll();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const reviewPurge = useMutation({
    mutationFn: ({ approvalId, approve }: { approvalId: number; approve: boolean }) =>
      httpClient.post(`/projects/${projectId}/recycle-bin/purge-approvals/${approvalId}/review`, {
        decision: approve ? 'approve' : 'reject',
        comment: approve ? '确认彻底清理' : '驳回彻底清理',
      }),
    onSuccess: () => {
      message.success('永久删除审批已处理');
      refreshAll();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreCase = useMutation({
    mutationFn: (caseId: number) => testManagementApi.restoreCase(projectId!, caseId),
    onSuccess: () => {
      message.success('归档测试用例已恢复');
      refreshAll();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="回收站"
        subtitle="统一管理软删除测试资产、接口、缺陷与报告，支持批量冲突恢复与受控永久删除审批"
      />
      <Alert
        type="info"
        showIcon
        message="历史执行记录与正在被引用的系统配置受保护不可直接物理删除；永久清理必须经项目维护者或管理员审批。"
      />
      <Card size="small">
        <Tabs
          items={[
            {
              key: 'unified',
              label: `统一回收站 (${recycleQuery.data?.total ?? 0})`,
              children: (
                <>
                  <div className="atp-toolbar">
                    <Space wrap>
                      <Select
                        allowClear
                        placeholder="按资源类型筛选"
                        style={{ width: 160 }}
                        value={resourceType}
                        onChange={setResourceType}
                        options={(typesQuery.data ?? []).map((t) => ({ value: t, label: t }))}
                      />
                      <Input.Search allowClear placeholder="搜索资源名称" style={{ width: 220 }} onSearch={setKeyword} />
                      <Select
                        style={{ width: 150 }}
                        value={conflictStrategy}
                        onChange={setConflictStrategy}
                        options={[
                          { value: 'rename', label: '冲突自动改名' },
                          { value: 'reject', label: '冲突拒绝恢复' },
                        ]}
                      />
                    </Space>
                    {selectedIds.length > 0 ? (
                      <Button
                        type="primary"
                        size="small"
                        icon={<UndoOutlined />}
                        loading={restoreUnified.isPending}
                        onClick={() => restoreUnified.mutate(selectedIds)}
                      >
                        批量恢复 ({selectedIds.length})
                      </Button>
                    ) : null}
                  </div>
                  <Table<RecycleRecordRow>
                    size="small"
                    rowKey="id"
                    loading={recycleQuery.isFetching}
                    dataSource={recycleQuery.data?.items ?? []}
                    rowSelection={{ selectedRowKeys: selectedIds, onChange: (keys) => setSelectedIds(keys as number[]) }}
                    columns={[
                      { title: '类型', dataIndex: 'resource_type', width: 130, render: (v: string) => <Tag>{v}</Tag> },
                      { title: '资源名称', dataIndex: 'resource_name', ellipsis: true },
                      { title: '状态', dataIndex: 'status', width: 110, render: (v: string) => <StatusTag value={v} /> },
                      { title: '删除原因', dataIndex: 'delete_reason', ellipsis: true, render: (v: string) => v || '—' },
                      { title: '删除时间', dataIndex: 'deleted_at', width: 165, render: (v: string) => formatDateTime(v) },
                      {
                        title: '操作',
                        width: 170,
                        render: (_, row) => (
                          <Space size={4}>
                            {row.status === 'deleted' ? (
                              <>
                                <Popconfirm title="确认恢复该资源？" onConfirm={() => restoreUnified.mutate([row.id])}>
                                  <Button size="small" type="link" icon={<UndoOutlined />}>恢复</Button>
                                </Popconfirm>
                                <Popconfirm title="提交永久删除审批？审批通过后不可恢复。" onConfirm={() => requestPurge.mutate(row.id)}>
                                  <Button size="small" type="link" danger icon={<DeleteOutlined />}>申请清理</Button>
                                </Popconfirm>
                              </>
                            ) : <Tag>{row.status}</Tag>}
                          </Space>
                        ),
                      },
                    ]}
                  />
                </>
              ),
            },
            {
              key: 'approvals',
              label: `永久删除审批 (${approvalsQuery.data?.length ?? 0})`,
              children: (
                <Table<PurgeApprovalRow>
                  size="small"
                  rowKey="id"
                  loading={approvalsQuery.isFetching}
                  dataSource={approvalsQuery.data ?? []}
                  columns={[
                    { title: '类型', dataIndex: 'resource_type', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '资源名称', dataIndex: 'resource_name' },
                    { title: '申请原因', dataIndex: 'reason' },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    {
                      title: '审批操作',
                      width: 150,
                      render: (_, row) => row.status === 'pending' ? (
                        <Space size={4}>
                          <Button size="small" type="primary" danger onClick={() => reviewPurge.mutate({ approvalId: row.id, approve: true })}>批准清理</Button>
                          <Button size="small" onClick={() => reviewPurge.mutate({ approvalId: row.id, approve: false })}>驳回</Button>
                        </Space>
                      ) : <Tag>{row.status}</Tag>,
                    },
                  ]}
                />
              ),
            },
            {
              key: 'archived-cases',
              label: `已归档用例 (${archivedCasesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={archivedCasesQuery.isFetching}
                  dataSource={archivedCasesQuery.data ?? []}
                  columns={[
                    { title: '用例标题', dataIndex: 'title' },
                    { title: '优先级', dataIndex: 'priority', width: 85, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '归档时间', dataIndex: 'archived_at', width: 165, render: (v: string | null) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 100,
                      render: (_, r) => (
                        <Popconfirm title="确认恢复该测试用例？" onConfirm={() => restoreCase.mutate(r.id)}>
                          <Button size="small" type="link" icon={<UndoOutlined />}>恢复</Button>
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              ),
            },
          ]}
        />
      </Card>
    </div>
  );
}
