/**
 * 我的任务管理页（/workspace/ai/tasks）：
 * 解析统一 Job 与 Agent 会话记录，支持按状态筛选、搜索与一键跳转协作工作台。
 */
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Input, Segmented, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { httpClient } from '@/shared/api/httpClient';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface JobRow {
  id: number;
  job_type: string;
  status: string;
  progress: number;
  error_message: string;
  created_at: string;
}

export function MyTasksPage() {
  const { projectId } = useWorkspace();
  if (!projectId) return <ProjectRequiredState />;
  return <MyTasksBody projectId={projectId} />;
}

function MyTasksBody({ projectId }: { projectId: number }) {
  const navigate = useNavigate();
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const [keyword, setKeyword] = useState('');

  const sessions = useQuery({
    queryKey: ['project', projectId, 'my-tasks-sessions'],
    queryFn: () => agentWorkbenchApi.listSessions(projectId),
  });
  const jobs = useQuery({
    queryKey: ['project', projectId, 'my-tasks-jobs'],
    queryFn: async () => {
      const resp = await httpClient.get<{ items: JobRow[] }>(`/projects/${projectId}/jobs`, {
        params: { page: 1, page_size: 50 },
      });
      return resp.data.items;
    },
  });

  if (sessions.isPending && jobs.isPending) return <LoadingState tip="正在加载任务列表…" />;
  if (sessions.isError) return <ErrorState error={sessions.error} onRetry={sessions.refetch} />;

  const sessionRows = (sessions.data ?? []).filter((item) => {
    const matchStatus = statusFilter === 'all' || item.status === statusFilter;
    const matchKey = !keyword.trim() || item.title.toLowerCase().includes(keyword.trim().toLowerCase());
    return matchStatus && matchKey;
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="我的任务"
        subtitle="跨会话统一管理 SuperAgent 协作任务、恢复、重试与定位产物"
        extra={(
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => { void sessions.refetch(); void jobs.refetch(); }}>刷新</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/workspace/ai/new')}>新建任务</Button>
          </Space>
        )}
      />
      <Card size="small">
        <div className="atp-toolbar">
          <Segmented
            value={statusFilter}
            onChange={(val) => setStatusFilter(String(val))}
            options={[
              { label: '全部', value: 'all' },
              { label: '活跃中', value: 'active' },
              { label: '待处理', value: 'waiting_approval' },
              { label: '已取消', value: 'cancelled' },
              { label: '已归档', value: 'archived' },
            ]}
          />
          <Input.Search
            allowClear
            placeholder="搜索任务名称"
            style={{ width: 240 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>
        <Table
          size="small"
          rowKey="id"
          dataSource={sessionRows}
          pagination={{ pageSize: 12 }}
          columns={[
            { title: '任务标题', dataIndex: 'title', render: (v: string, row) => <Button type="link" style={{ padding: 0 }} onClick={() => navigate(`/workspace/ai/workbench?sessionId=${row.id}`)}>{v}</Button> },
            { title: '状态', dataIndex: 'status', width: 120, render: (v: string) => <StatusTag value={v} /> },
            { title: '已用 Token', dataIndex: 'total_tokens', width: 120 },
            { title: '更新时间', dataIndex: 'updated_at', width: 180, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              key: 'actions',
              width: 120,
              render: (_: unknown, row) => (
                <Button size="small" onClick={() => navigate(`/workspace/ai/workbench?sessionId=${row.id}`)}>
                  打开工作台
                </Button>
              ),
            },
          ]}
        />
      </Card>
      <Card size="small" title="关联底层执行作业（Job）">
        <Table<JobRow>
          size="small"
          rowKey="id"
          loading={jobs.isPending}
          dataSource={jobs.data ?? []}
          pagination={{ pageSize: 8 }}
          columns={[
            { title: '作业 ID', dataIndex: 'id', width: 90, render: (v: number) => `#${v}` },
            { title: '类型', dataIndex: 'job_type', width: 140, render: (v: string) => <Tag>{v}</Tag> },
            { title: '状态', dataIndex: 'status', width: 120, render: (v: string) => <StatusTag value={v} /> },
            { title: '进度', dataIndex: 'progress', width: 90, render: (v: number) => `${v}%` },
            { title: '错误信息', dataIndex: 'error_message', ellipsis: true, render: (v: string) => v || '—' },
            { title: '创建时间', dataIndex: 'created_at', width: 180, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </div>
  );
}
