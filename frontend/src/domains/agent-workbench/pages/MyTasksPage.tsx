/**
 * 我的任务管理页（/workspace/ai/tasks）：
 * 真实加载 SuperAgent 协作任务与底层 Job，支持全部/我的/运行中/等待人工/已完成/失败/已取消视图筛选、
 * 关键词搜索、直接打开协作工作台与失败/中断任务一键恢复。
 */
import { PlusOutlined, RedoOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Segmented, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { superagentApi, type SuperAgentTask } from '../api/superagentApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { useAuth } from '@/shared/auth/AuthContext';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface JobRow {
  id: number;
  job_type: string;
  status: string;
  phase?: string;
  progress: number;
  error_message: string;
  created_at: string;
}

type TaskViewFilter = 'all' | 'mine' | 'running' | 'waiting' | 'completed' | 'failed' | 'cancelled';

const RUNNING_PHASES = new Set(['planning', 'running', 'resuming', 'pause_requested']);
const WAITING_PHASES = new Set(['waiting_input', 'waiting_approval', 'paused']);
const FAILED_PHASES = new Set(['failed', 'partially_failed', 'timed_out']);

function matchViewFilter(task: SuperAgentTask, filter: TaskViewFilter, userId?: number): boolean {
  if (filter === 'all') return true;
  if (filter === 'mine') return userId ? task.created_by === userId : true;
  if (filter === 'running') return RUNNING_PHASES.has(task.phase);
  if (filter === 'waiting') return WAITING_PHASES.has(task.phase);
  if (filter === 'completed') return task.phase === 'completed';
  if (filter === 'failed') return FAILED_PHASES.has(task.phase);
  if (filter === 'cancelled') return task.phase === 'cancelled';
  return true;
}

export function MyTasksPage() {
  const { projectId } = useWorkspace();
  if (!projectId) return <ProjectRequiredState />;
  return <MyTasksBody projectId={projectId} />;
}

function MyTasksBody({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const { user } = useAuth();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [viewFilter, setViewFilter] = useState<TaskViewFilter>('all');
  const [keyword, setKeyword] = useState('');
  const [recoveringId, setRecoveringId] = useState<number | null>(null);

  const tasksQuery = useQuery({
    queryKey: ['superagent', projectId, 'my-tasks'],
    queryFn: () => superagentApi.listTasks(projectId, { limit: 100, execution_only: true }),
  });
  const jobsQuery = useQuery({
    queryKey: ['project', projectId, 'my-tasks-jobs'],
    queryFn: async () => {
      const resp = await httpClient.get<{ items: JobRow[] }>(`/projects/${projectId}/jobs`, {
        params: { page: 1, page_size: 50 },
      });
      return resp.data.items;
    },
  });

  async function handleRecover(taskId: number) {
    setRecoveringId(taskId);
    try {
      const res = await superagentApi.recoverTask(projectId, taskId);
      message.success(
        `恢复完成：已重入队 ${res.recovered_worker_ids.length} 个中断 Worker，需手动核查 ${res.manual_retry_required.length} 项`,
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: ['superagent', projectId, 'my-tasks'] }),
        client.invalidateQueries({ queryKey: ['project', projectId, 'my-tasks-jobs'] }),
      ]);
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setRecoveringId(null);
    }
  }

  if (tasksQuery.isPending && jobsQuery.isPending) return <LoadingState tip="正在加载任务列表…" />;
  if (tasksQuery.isError) return <ErrorState error={tasksQuery.error} onRetry={tasksQuery.refetch} />;

  const kw = keyword.trim().toLowerCase();
  const filteredTasks = (tasksQuery.data ?? []).filter((item) => {
    const matchView = matchViewFilter(item, viewFilter, user?.id);
    const matchKey = !kw || `${item.title} ${item.goal} ${item.status_reason} #${item.id}`.toLowerCase().includes(kw);
    return matchView && matchKey;
  });

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="我的任务"
        subtitle="跨任务统一管理 SuperAgent 协作编排、实时追踪、恢复中断 Worker 与定位草稿产物"
        extra={(
          <Space>
            <Button icon={<ReloadOutlined />} onClick={() => { void tasksQuery.refetch(); void jobsQuery.refetch(); }}>
              刷新
            </Button>
            <Button onClick={() => navigate('/workspace/ai/inbox')}>待处理事项</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => navigate('/workspace/ai/new')}>
              新建任务
            </Button>
          </Space>
        )}
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Segmented
            value={viewFilter}
            onChange={(val) => setViewFilter(val as TaskViewFilter)}
            options={[
              { label: '全部', value: 'all' },
              { label: '我的', value: 'mine' },
              { label: '运行中', value: 'running' },
              { label: '等待人工', value: 'waiting' },
              { label: '已完成', value: 'completed' },
              { label: '失败', value: 'failed' },
              { label: '已取消', value: 'cancelled' },
            ]}
          />
          <Input.Search
            allowClear
            placeholder="搜索任务标题、目标或 #ID"
            style={{ width: 240 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>

        <Table<SuperAgentTask>
          size="small"
          rowKey="id"
          dataSource={filteredTasks}
          pagination={{ pageSize: 12 }}
          columns={[
            {
              title: '任务',
              dataIndex: 'title',
              render: (v: string, row) => (
                <Space direction="vertical" size={0}>
                  <Button type="link" style={{ padding: 0, height: 'auto' }} onClick={() => navigate(`/workspace/ai/workbench/${row.id}`)}>
                    #{row.id} {v}
                  </Button>
                  {row.status_reason ? (
                    <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{row.status_reason}</Typography.Text>
                  ) : null}
                </Space>
              ),
            },
            { title: '模式', dataIndex: 'mode', width: 96, render: (v: string) => <Tag color="cyan">{v}</Tag> },
            { title: '阶段', dataIndex: 'phase', width: 120, render: (v: string) => <StatusTag value={v} /> },
            { title: '计划版本', dataIndex: 'current_plan_version', width: 88, render: (v: number) => `v${v}` },
            {
              title: 'Token 用量',
              key: 'usage',
              width: 120,
              render: (_: unknown, r) => {
                const u = (r.usage_json ?? {}) as Record<string, unknown>;
                const total = Number(u.total_tokens ?? u.charged_tokens ?? u.observed_tokens ?? 0) || 0;
                return `${total.toLocaleString()} tok`;
              },
            },
            { title: '更新时间', dataIndex: 'updated_at', width: 165, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              key: 'actions',
              width: 185,
              render: (_: unknown, row) => {
                const canRecover = FAILED_PHASES.has(row.phase) || RUNNING_PHASES.has(row.phase);
                return (
                  <Space size={6}>
                    <Button size="small" type="primary" ghost onClick={() => navigate(`/workspace/ai/workbench/${row.id}`)}>
                      打开工作台
                    </Button>
                    {canRecover ? (
                      <Button
                        size="small"
                        icon={<RedoOutlined />}
                        loading={recoveringId === row.id}
                        onClick={() => void handleRecover(row.id)}
                      >
                        恢复
                      </Button>
                    ) : null}
                  </Space>
                );
              },
            },
          ]}
        />
      </Card>

      <Card size="small" title="关联底层执行作业（Job）">
        <Table<JobRow>
          size="small"
          rowKey="id"
          loading={jobsQuery.isPending}
          dataSource={jobsQuery.data ?? []}
          pagination={{ pageSize: 8 }}
          columns={[
            { title: '作业 ID', dataIndex: 'id', width: 90, render: (v: number) => `#${v}` },
            { title: '类型', dataIndex: 'job_type', width: 150, render: (v: string) => <Tag>{v}</Tag> },
            { title: '状态', key: 'status', width: 120, render: (_: unknown, r) => <StatusTag value={r.phase || r.status} /> },
            { title: '进度', dataIndex: 'progress', width: 84, render: (v: number) => `${v}%` },
            { title: '错误信息', dataIndex: 'error_message', ellipsis: true, render: (v: string) => v || '—' },
            { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </div>
  );
}
