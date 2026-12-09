/**
 * 协作工作台右栏子视图：页面上下文（服务端二次鉴权快照）与执行 Trace（实时事件 + Worker 用量 + 工具审计）。
 */
import { HistoryOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Descriptions, Space, Table, Tag, Typography } from 'antd';
import {
  superagentApi,
  type SuperAgentEventEnvelope,
  type SuperAgentTask,
} from '../api/superagentApi';
import { TaskUsageSummaryCard } from './TaskUsageSummaryCard';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

export function TaskPageContextView({ task }: { task: SuperAgentTask }) {
  const ctx = task.page_context_json ?? {};
  const resolved: Array<Record<string, unknown>> = Array.isArray(ctx.resolved_resources)
    ? (ctx.resolved_resources as Array<Record<string, unknown>>)
    : (task.context_refs_json ?? []).filter(
        (item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'),
      );
  const rejected = Array.isArray(ctx.rejected_ids)
    ? (ctx.rejected_ids as Array<Record<string, unknown>>)
    : [];
  const allowedActions = Array.isArray(ctx.effective_allowed_actions)
    ? (ctx.effective_allowed_actions as string[])
    : [];
  const staleDetails = Array.isArray(ctx.stale_details)
    ? (ctx.stale_details as Array<Record<string, unknown>>)
    : [];
  const narrowingWarning = Boolean(ctx.narrowing_warning);
  const omittedCount = typeof ctx.omitted_count === 'number' ? ctx.omitted_count : 0;
  const retrievalMode = String(ctx.knowledge_retrieval ?? 'auto');

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <Alert
        type="info"
        showIcon
        message={String(ctx.trust_boundary_notice ?? '所有页面上下文均经服务端按当前项目角色二次鉴权解析，并标记为不可信业务数据。')}
      />
      {narrowingWarning ? (
        <Alert
          type="info"
          showIcon
          message={String(ctx.narrowing_message || `超出单轮内联上限的 ${omittedCount} 项资产已纳入 Manifest 分片账本，请在「分片与覆盖」标签查看完整进度与重试失败分片。`)}
        />
      ) : null}
      {Boolean(ctx.stale_warning) ? (
        <Alert
          type="warning"
          showIcon
          message={`检测到 ${staleDetails.length} 项引用版本较客户端提示已更新，执行与入库时将基于服务端最新版复核。`}
        />
      ) : null}
      <Card size="small" title="服务端鉴权与上下文元信息">
        <Descriptions size="small" column={2}>
          <Descriptions.Item label="生效项目角色"><Tag color="cyan">{String(ctx.effective_role ?? 'viewer')}</Tag></Descriptions.Item>
          <Descriptions.Item label="知识检索模式"><Tag color="blue">{retrievalMode}</Tag></Descriptions.Item>
          <Descriptions.Item label="来源路由">{String(ctx.route || '—')}</Descriptions.Item>
          <Descriptions.Item label="主资源类型">{String(ctx.resource_type || '—')}</Descriptions.Item>
          <Descriptions.Item label="上下文标识">{String(ctx.context_reference || '—')}</Descriptions.Item>
          <Descriptions.Item label="作用域统计">
            {`已载入 ${resolved.length} 项${omittedCount > 0 ? ` · 省略 ${omittedCount} 项` : ''}`}
          </Descriptions.Item>
          <Descriptions.Item label="允许动作" span={2}>
            <Space wrap size={4}>{allowedActions.map((a) => <Tag key={a}>{a}</Tag>)}</Space>
          </Descriptions.Item>
        </Descriptions>
      </Card>
      <Card size="small" title={`已解析授权资源 (${resolved.length})`}>
        {resolved.length === 0 ? (
          <EmptyState description="当前任务未挂载具体业务资产引用" />
        ) : (
          <Table<Record<string, unknown>>
            size="small"
            rowKey={(r) => `${String(r.resource_type ?? 'res')}-${String(r.id ?? r.title ?? '')}`}
            pagination={false}
            dataSource={resolved}
            columns={[
              { title: '类型', dataIndex: 'resource_type', width: 120, render: (v: unknown) => <Tag color="blue">{String(v ?? '')}</Tag> },
              { title: 'ID', dataIndex: 'id', width: 80, render: (v: unknown) => `#${String(v ?? '')}` },
              { title: '标题 / 路径', key: 'title', render: (_: unknown, r) => String(r.title ?? r.rel_path ?? r.path ?? r.code ?? '—') },
              { title: '服务端版本', dataIndex: 'version', width: 120, render: (v: unknown) => <Tag>{String(v ?? '—')}</Tag> },
            ]}
          />
        )}
      </Card>
      {rejected.length > 0 ? (
        <Alert
          type="warning"
          showIcon
          message={`服务端权限隔离已自动拦截 ${rejected.length} 项越权或已删除资源 ID`}
          description={<pre style={{ margin: 0, fontSize: 11 }}>{safeJsonStringify(rejected)}</pre>}
        />
      ) : null}
    </Space>
  );
}

export function TaskTraceView({
  projectId,
  task,
  taskId,
  liveEvents,
  hasOlderEvents = false,
  loadingOlder = false,
  onLoadOlderEvents,
}: {
  projectId: number;
  task?: SuperAgentTask | null;
  taskId: number;
  liveEvents: SuperAgentEventEnvelope[];
  hasOlderEvents?: boolean;
  loadingOlder?: boolean;
  onLoadOlderEvents?: () => void | Promise<void>;
}) {
  const tracesQuery = useQuery({
    queryKey: ['superagent', projectId, 'ai-traces', taskId],
    queryFn: () => superagentApi.listAiTraces(projectId, { task_id: taskId, limit: 100 }),
  });

  if (tracesQuery.isPending) return <LoadingState tip="正在加载执行 Trace 与工具审计…" />;
  if (tracesQuery.isError) return <ErrorState error={tracesQuery.error} onRetry={tracesQuery.refetch} />;

  const data = tracesQuery.data;
  const sortedLive = [...liveEvents].sort((a, b) => Number(b.id) - Number(a.id));

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <div className="atp-toolbar" style={{ marginBottom: 0 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          实时事件 {sortedLive.length} 条 · Worker Trace {data?.workers.length ?? 0} 条 · 工具审计 {data?.tool_logs.length ?? 0} 条
        </Typography.Text>
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void tracesQuery.refetch()}>刷新 Trace</Button>
      </div>
      {task ? <TaskUsageSummaryCard task={task} compact /> : null}

      <Card
        size="small"
        title="实时持久化事件流（按游标去重）"
        extra={hasOlderEvents && onLoadOlderEvents ? (
          <Button size="small" icon={<HistoryOutlined />} loading={loadingOlder} onClick={() => void onLoadOlderEvents()}>
            加载更早事件
          </Button>
        ) : null}
      >
        {sortedLive.length === 0 ? (
          <Typography.Text type="secondary">暂无任务事件</Typography.Text>
        ) : (
          <Table<SuperAgentEventEnvelope>
            size="small" rowKey={(r) => String(r.id || r.event_id)} pagination={{ pageSize: 8 }} dataSource={sortedLive}
            columns={[
              { title: '游标', dataIndex: 'id', width: 72, render: (v: number) => `#${v}` },
              {
                title: '事件类型',
                key: 'type',
                width: 195,
                render: (_: unknown, r) => (
                  <Space size={4} wrap>
                    <Tag color="blue" style={{ margin: 0 }}>{r.event_type || r.event_family}</Tag>
                    {r.attempt_id ? <Tag style={{ margin: 0, fontSize: 11 }}>{r.attempt_id}</Tag> : null}
                  </Space>
                ),
              },
              { title: 'Worker', dataIndex: 'worker_run_id', width: 76, render: (v: number | null) => (v ? `#${v}` : '—') },
              { title: '时间', dataIndex: 'timestamp', width: 145, render: (v: string | null) => formatDateTime(v) },
              { title: '负载摘要', key: 'payload', ellipsis: true, render: (_: unknown, r) => safeJsonStringify(r.payload, 0) },
            ]}
          />
        )}
      </Card>

      <Card size="small" title="Worker 模型路由与用量 Trace">
        <Table
          size="small" rowKey="worker_run_id" pagination={{ pageSize: 6 }} dataSource={data?.workers ?? []}
          columns={[
            { title: '节点', dataIndex: 'node_key', width: 120 },
            { title: '阶段', dataIndex: 'phase', width: 100, render: (v: string) => <StatusTag value={v} /> },
            { title: '模型 / 厂商', key: 'model', render: (_: unknown, r) => `${r.actual_model_name || '—'} (${r.actual_provider || '—'})` },
            { title: '工具数', dataIndex: 'tool_calls_count', width: 72 },
            { title: '重试', dataIndex: 'attempt_no', width: 64 },
          ]}
        />
      </Card>

      <Card size="small" title="工具执行审计日志 (ToolExecutionLog)">
        <Table
          size="small" rowKey="id" pagination={{ pageSize: 6 }} dataSource={data?.tool_logs ?? []}
          columns={[
            { title: '工具名', dataIndex: 'tool_name', width: 150, render: (v: string) => <Tag>{v}</Tag> },
            { title: '来源', dataIndex: 'tool_source', width: 90 },
            { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <StatusTag value={v} /> },
            { title: '耗时(ms)', dataIndex: 'duration_ms', width: 88 },
            { title: '时间', dataIndex: 'created_at', width: 150, render: (v: string) => formatDateTime(v) },
          ]}
        />
      </Card>
    </Space>
  );
}
