/**
 * 我的任务管理页（/workspace/ai/tasks）：
 * 全面接入服务端分页（/superagent/tasks/paged 与 /jobs），同步 URL 查询参数，
 * 支持关键词检索、我的任务切换、阶段过滤、稳定排序、打开协作工作台与失败/中断任务一键恢复。
 */
import { PlusOutlined, RedoOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Segmented, Select, Space, Table, Tag, Typography } from 'antd';
import { useCallback, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { superagentApi } from '../api/superagentApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { ExecutionJobOut, Paginated, Schemas } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type TaskRow = Schemas['SuperAgentTaskOut'];
type TaskSortBy = 'id' | 'created_at' | 'updated_at' | 'phase';
type SortOrder = 'asc' | 'desc';

const RECOVERABLE_PHASES = new Set(['planning', 'running', 'resuming', 'pause_requested', 'failed', 'partially_failed', 'timed_out']);
const PHASE_OPTIONS = [
  { label: '全部阶段', value: '' }, { label: '规划中', value: 'planning' }, { label: '执行中', value: 'running' },
  { label: '等待输入', value: 'waiting_input' }, { label: '等待审批', value: 'waiting_approval' },
  { label: '已暂停', value: 'paused' }, { label: '已完成', value: 'completed' }, { label: '失败', value: 'failed' },
  { label: '部分失败', value: 'partially_failed' }, { label: '已取消', value: 'cancelled' }, { label: '已超时', value: 'timed_out' },
];
const JOB_STATUS_OPTIONS = [
  { label: '全部状态', value: '' }, { label: '排队中', value: 'queued' }, { label: '运行中', value: 'running' },
  { label: '成功', value: 'succeeded' }, { label: '失败', value: 'failed' }, { label: '已取消', value: 'cancelled' },
];
const SORT_OPTIONS = [
  { label: '更新时间（新→旧）', value: 'updated_at:desc' }, { label: '更新时间（旧→新）', value: 'updated_at:asc' },
  { label: '创建时间（新→旧）', value: 'created_at:desc' }, { label: '任务 ID（大→小）', value: 'id:desc' },
  { label: '阶段名称（升序）', value: 'phase:asc' },
];

function readPosInt(sp: URLSearchParams, key: string, fallback: number, max = 100): number {
  const parsed = Number.parseInt(sp.get(key) ?? '', 10);
  return Number.isFinite(parsed) && parsed >= 1 ? Math.min(parsed, max) : fallback;
}

function readSortBy(raw: string | null): TaskSortBy {
  return raw === 'id' || raw === 'created_at' || raw === 'updated_at' || raw === 'phase' ? raw : 'updated_at';
}

export function MyTasksPage() {
  const { projectId } = useWorkspace();
  if (!projectId) return <ProjectRequiredState />;
  return <MyTasksBody projectId={projectId} />;
}

function MyTasksBody({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [recoveringId, setRecoveringId] = useState<number | null>(null);

  const page = readPosInt(searchParams, 'page', 1, 10000);
  const pageSize = readPosInt(searchParams, 'page_size', 15, 100);
  const keyword = searchParams.get('keyword') ?? '';
  const mine = searchParams.get('mine') === '1';
  const phase = searchParams.get('phase') ?? '';
  const sortBy = readSortBy(searchParams.get('sort_by'));
  const sortOrder: SortOrder = searchParams.get('sort_order') === 'asc' ? 'asc' : 'desc';

  const jobPage = readPosInt(searchParams, 'job_page', 1, 10000);
  const jobPageSize = readPosInt(searchParams, 'job_page_size', 10, 100);
  const jobStatus = searchParams.get('job_status') ?? '';

  const [keywordInput, setKeywordInput] = useState(keyword);

  const patchParams = useCallback((updates: Record<string, string | number | null | undefined>) => {
    const next = new URLSearchParams(searchParams);
    for (const [k, v] of Object.entries(updates)) {
      if (v === null || v === undefined || v === '') next.delete(k);
      else next.set(k, String(v));
    }
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams]);

  const tasksQuery = useQuery({
    queryKey: ['superagent', projectId, 'tasks-paged', page, pageSize, keyword, mine, phase, sortBy, sortOrder],
    queryFn: () =>
      superagentApi.listTasksPaged(projectId, {
        page, page_size: pageSize, keyword: keyword.trim() || undefined,
        mine, phase: phase || undefined, execution_only: true, sort_by: sortBy, sort_order: sortOrder,
      }),
  });

  const jobsQuery = useQuery({
    queryKey: ['project', projectId, 'my-tasks-jobs-paged', jobPage, jobPageSize, jobStatus],
    queryFn: () =>
      httpClient
        .get<Paginated<ExecutionJobOut>>(`/projects/${projectId}/jobs`, {
          params: { page: jobPage, page_size: jobPageSize, status: jobStatus || undefined },
        })
        .then((r) => r.data),
  });

  async function handleRecover(taskId: number) {
    setRecoveringId(taskId);
    try {
      const res = await superagentApi.recoverTask(projectId, taskId);
      message.success(
        `恢复完成：已重入队 ${res.recovered_worker_ids.length} 个中断 Worker，需手动核查 ${res.manual_retry_required.length} 项`,
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks-paged'] }),
        client.invalidateQueries({ queryKey: ['project', projectId, 'my-tasks-jobs-paged'] }),
      ]);
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setRecoveringId(null);
    }
  }

  if (tasksQuery.isPending && !tasksQuery.data && jobsQuery.isPending && !jobsQuery.data) {
    return <LoadingState tip="正在加载任务列表…" />;
  }
  if (tasksQuery.isError) return <ErrorState error={tasksQuery.error} onRetry={tasksQuery.refetch} />;

  const taskData = tasksQuery.data;
  const jobData = jobsQuery.data;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="我的任务"
        subtitle="服务端分页管理 SuperAgent 协作编排、实时追踪、恢复中断 Worker 与底层执行作业"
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
          <Space wrap size={8}>
            <Segmented
              value={mine ? 'mine' : 'all'}
              onChange={(val) => patchParams({ mine: val === 'mine' ? '1' : null, page: 1 })}
              options={[
                { label: '全部任务', value: 'all' },
                { label: '我发起的', value: 'mine' },
              ]}
            />
            <Select
              size="small"
              style={{ width: 130 }}
              aria-label="按阶段筛选"
              value={phase}
              onChange={(val) => patchParams({ phase: val || null, page: 1 })}
              options={PHASE_OPTIONS}
            />
            <Select
              size="small" style={{ width: 145 }} aria-label="排序字段"
              value={`${sortBy}:${sortOrder}`} options={SORT_OPTIONS}
              onChange={(val) => {
                const [by, order] = val.split(':');
                patchParams({ sort_by: by, sort_order: order, page: 1 });
              }}
            />
          </Space>
          <Input.Search
            allowClear
            placeholder="搜索任务标题或目标…"
            style={{ width: 250 }}
            value={keywordInput}
            onChange={(e) => {
              const v = e.target.value;
              setKeywordInput(v);
              if (!v) patchParams({ keyword: null, page: 1 });
            }}
            onSearch={(val) => patchParams({ keyword: val.trim() || null, page: 1 })}
          />
        </div>

        <Table<TaskRow>
          size="small"
          rowKey="id"
          loading={tasksQuery.isFetching}
          dataSource={taskData?.items ?? []}
          pagination={{
            current: taskData?.page ?? page,
            pageSize: taskData?.page_size ?? pageSize,
            total: taskData?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: [10, 15, 20, 50],
            showTotal: (total) => `共 ${total} 条任务`,
            onChange: (nextPage, nextSize) => patchParams({ page: nextPage, page_size: nextSize }),
          }}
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
            { title: '模式', dataIndex: 'mode', width: 92, render: (v: string) => <Tag color="cyan">{v}</Tag> },
            { title: '阶段', dataIndex: 'phase', width: 118, render: (v: string) => <StatusTag value={v} /> },
            { title: '计划版本', dataIndex: 'current_plan_version', width: 84, render: (v: number) => `v${v}` },
            {
              title: 'Token 用量',
              key: 'usage',
              width: 116,
              render: (_: unknown, r) => {
                const u = r.usage_json ?? {};
                const total = Number(u.total_tokens ?? u.charged_tokens ?? u.observed_tokens ?? 0) || 0;
                return `${total.toLocaleString()} tok`;
              },
            },
            { title: '更新时间', dataIndex: 'updated_at', width: 162, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              key: 'actions',
              width: 180,
              render: (_: unknown, row) => (
                <Space size={6}>
                  <Button size="small" type="primary" ghost onClick={() => navigate(`/workspace/ai/workbench/${row.id}`)}>
                    打开工作台
                  </Button>
                  {RECOVERABLE_PHASES.has(row.phase) ? (
                    <Button size="small" icon={<RedoOutlined />} loading={recoveringId === row.id} onClick={() => void handleRecover(row.id)}>
                      恢复
                    </Button>
                  ) : null}
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Card
        size="small"
        title="关联底层执行作业（Job）"
        extra={(
          <Select
            size="small"
            style={{ width: 120 }}
            aria-label="按作业状态筛选"
            value={jobStatus}
            onChange={(val) => patchParams({ job_status: val || null, job_page: 1 })}
            options={JOB_STATUS_OPTIONS}
          />
        )}
      >
        <Table<ExecutionJobOut>
          size="small"
          rowKey="id"
          loading={jobsQuery.isFetching}
          dataSource={jobData?.items ?? []}
          pagination={{
            current: jobData?.page ?? jobPage,
            pageSize: jobData?.page_size ?? jobPageSize,
            total: jobData?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: [10, 20, 50],
            showTotal: (total) => `共 ${total} 条作业`,
            onChange: (nextPage, nextSize) => patchParams({ job_page: nextPage, job_page_size: nextSize }),
          }}
          columns={[
            { title: '作业 ID', dataIndex: 'id', width: 90, render: (v: number) => `#${v}` },
            { title: '类型', dataIndex: 'job_type', width: 150, render: (v: string) => <Tag>{v}</Tag> },
            { title: '状态', key: 'status', width: 120, render: (_: unknown, r) => <StatusTag value={r.status} /> },
            { title: '进度', dataIndex: 'progress', width: 84, render: (v: number) => `${v}%` },
            { title: '错误信息', dataIndex: 'error_message', ellipsis: true, render: (v: string) => v || '—' },
            { title: '创建时间', dataIndex: 'created_at', width: 162, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </div>
  );
}
