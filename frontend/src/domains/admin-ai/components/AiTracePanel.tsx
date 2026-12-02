/**
 * 项目级 AI 全链路观测 Trace 面板：
 * 展示 Worker 实际调用模型与厂商、耗时、Token/成本明细、事件流及工具审计日志。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, InputNumber, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  teamsApi,
  type AiTraceEventRow,
  type AiTraceToolLogRow,
  type AiTraceWorkerRow,
} from '../api/teamsApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

function calcWorkerDuration(started: string | null, finished: string | null): string {
  if (!started || !finished) return '-';
  const diff = new Date(finished).getTime() - new Date(started).getTime();
  return Number.isFinite(diff) && diff >= 0 ? formatDuration(diff) : '-';
}

function readUsageNumber(usage: Record<string, unknown>, ...keys: string[]): number {
  for (const k of keys) {
    const val = usage?.[k];
    if (typeof val === 'number' && Number.isFinite(val)) return val;
  }
  return 0;
}

export function AiTracePanel({ projectId }: { projectId: number }) {
  const [taskIdFilter, setTaskIdFilter] = useState<number | undefined>();

  const tracesQuery = useQuery({
    queryKey: ['project', projectId, 'ai-traces', taskIdFilter ?? null],
    queryFn: () => teamsApi.listAiTraces(projectId, { task_id: taskIdFilter, limit: 80 }),
    enabled: Boolean(projectId),
  });

  if (tracesQuery.isPending) return <LoadingState tip="正在加载 AI 全链路观测 Trace..." />;
  if (tracesQuery.isError) return <ErrorState error={tracesQuery.error} onRetry={tracesQuery.refetch} />;

  const data = tracesQuery.data;
  const workers = data?.workers ?? [];
  const events = data?.events ?? [];
  const toolLogs = data?.tool_logs ?? [];

  return (
    <Space direction="vertical" className="atp-full-width" size={12}>
      <Space wrap>
        <Typography.Text type="secondary">按协作任务 ID 过滤：</Typography.Text>
        <InputNumber
          size="small"
          min={1}
          precision={0}
          placeholder="全部任务"
          style={{ width: 150 }}
          value={taskIdFilter}
          onChange={(val) => setTaskIdFilter(val ?? undefined)}
        />
        <Button size="small" icon={<ReloadOutlined />} loading={tracesQuery.isFetching} onClick={() => void tracesQuery.refetch()}>
          刷新 Trace
        </Button>
      </Space>

      <Tabs
        size="small"
        items={[
          {
            key: 'workers',
            label: `Worker 执行与模型成本 (${workers.length})`,
            children: workers.length === 0 ? (
              <EmptyState description="暂无 Worker 执行记录" />
            ) : (
              <Table<AiTraceWorkerRow>
                size="small"
                rowKey="worker_run_id"
                pagination={{ pageSize: 10, showSizeChanger: false }}
                dataSource={workers}
                columns={[
                  { title: '任务 / 节点', width: 150, render: (_, r) => `#${r.task_id} · ${r.node_key}` },
                  { title: '角色模板', dataIndex: 'role_template', width: 130, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '阶段', dataIndex: 'phase', width: 100, render: (v: string) => <StatusTag value={v} /> },
                  {
                    title: '实际模型 / 厂商',
                    render: (_, r) => (
                      <Space size={4} wrap>
                        <Tag color="blue">{r.actual_model_name || '-'}</Tag>
                        {r.actual_provider ? <Tag>{r.actual_provider}</Tag> : null}
                      </Space>
                    ),
                  },
                  {
                    title: 'Token / 成本',
                    width: 170,
                    render: (_, r) => {
                      const totalTok = readUsageNumber(r.usage, 'total_tokens', 'tokens');
                      const cost = readUsageNumber(r.usage, 'cost_usd', 'estimated_cost_usd');
                      return (
                        <span>
                          {totalTok} tok / ${cost.toFixed(4)}
                        </span>
                      );
                    },
                  },
                  { title: '工具调用', dataIndex: 'tool_calls_count', width: 85 },
                  { title: '耗时', width: 95, render: (_, r) => calcWorkerDuration(r.started_at, r.finished_at) },
                  { title: '开始时间', dataIndex: 'started_at', width: 160, render: (v: string | null) => formatDateTime(v) },
                ]}
              />
            ),
          },
          {
            key: 'events',
            label: `协作事件流 (${events.length})`,
            children: events.length === 0 ? (
              <EmptyState description="暂无协作事件流记录" />
            ) : (
              <Table<AiTraceEventRow>
                size="small"
                rowKey="id"
                pagination={{ pageSize: 10, showSizeChanger: false }}
                dataSource={events}
                columns={[
                  { title: '任务', dataIndex: 'task_id', width: 80, render: (v: number) => `#${v}` },
                  { title: '事件类型', dataIndex: 'event_family', width: 160, render: (v: string) => <Tag color="cyan">{v}</Tag> },
                  {
                    title: 'Trace ID',
                    dataIndex: 'trace_id',
                    width: 140,
                    ellipsis: true,
                    render: (v: string) => <Typography.Text code>{v || '-'}</Typography.Text>,
                  },
                  {
                    title: '载荷摘要',
                    dataIndex: 'payload',
                    ellipsis: true,
                    render: (v: Record<string, unknown>) => (
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        {safeJsonStringify(v, 0).slice(0, 140)}
                      </Typography.Text>
                    ),
                  },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                ]}
              />
            ),
          },
          {
            key: 'tool-logs',
            label: `工具调用记录 (${toolLogs.length})`,
            children: toolLogs.length === 0 ? (
              <EmptyState description="暂无工具调用审计日志" />
            ) : (
              <Table<AiTraceToolLogRow>
                size="small"
                rowKey="id"
                pagination={{ pageSize: 10, showSizeChanger: false }}
                dataSource={toolLogs}
                columns={[
                  { title: '工具名称', dataIndex: 'tool_name' },
                  { title: '来源', dataIndex: 'tool_source', width: 100, render: (v: string) => <Tag>{v}</Tag> },
                  { title: '状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
                  { title: '耗时', dataIndex: 'duration_ms', width: 95, render: (v: number) => formatDuration(v) },
                  {
                    title: 'Trace ID',
                    dataIndex: 'trace_id',
                    width: 140,
                    ellipsis: true,
                    render: (v: string) => <Typography.Text code>{v || '-'}</Typography.Text>,
                  },
                  { title: '时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
                ]}
              />
            ),
          },
        ]}
      />
    </Space>
  );
}
