/**
 * Worker 并发执行监控面板：
 * - 展示每个 Worker 实例的实际模型/厂商、角色模板、阶段 phase、起止耗时、工具调用数、Token/成本与状态原因；
 * - 支持单 Worker 暂停（诚实展示 pause_requested 请求中状态）、取消与隔离重试；
 * - 点击「详情」弹出右侧 Drawer 展示完整 input_json / output_json 与该 Worker 专属事件流。
 */
import { EyeOutlined, PauseCircleOutlined, RedoOutlined, StopOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Descriptions, Drawer, Space, Statistic, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type { SuperAgentEventEnvelope, SuperAgentTask, WorkerControlAction, WorkerRun } from '../api/superagentApi';
import { TaskUsageSummaryCard } from './TaskUsageSummaryCard';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

interface WorkerExecutionPanelProps {
  task?: SuperAgentTask | null;
  workers: WorkerRun[];
  events: SuperAgentEventEnvelope[];
  busyWorkerId?: number | null;
  onControlWorker: (workerId: number, action: WorkerControlAction) => void;
}

function readUsageNumber(usage: Record<string, unknown>, ...keys: string[]): number {
  for (const key of keys) {
    const val = usage[key];
    if (typeof val === 'number' && Number.isFinite(val)) return val;
  }
  return 0;
}

function calcWorkerDurationMs(worker: WorkerRun): number | null {
  if (!worker.started_at) return null;
  const start = Date.parse(worker.started_at);
  const end = worker.finished_at ? Date.parse(worker.finished_at) : Date.now();
  return Number.isNaN(start) || Number.isNaN(end) ? null : Math.max(0, end - start);
}

export function WorkerExecutionPanel({
  task,
  workers,
  events,
  busyWorkerId,
  onControlWorker,
}: WorkerExecutionPanelProps) {
  const [detailWorkerId, setDetailWorkerId] = useState<number | null>(null);

  const summary = useMemo(() => {
    let running = 0;
    let completed = 0;
    let waiting = 0;
    let failed = 0;
    let totalTokens = 0;
    let totalCost = 0;
    for (const w of workers) {
      if (w.phase === 'running') running += 1;
      else if (w.phase === 'completed') completed += 1;
      else if (['waiting_input', 'waiting_approval', 'pause_requested', 'paused'].includes(w.phase)) waiting += 1;
      else if (['failed', 'timed_out'].includes(w.phase)) failed += 1;
      totalTokens += readUsageNumber(w.usage_json, 'total_tokens')
        || (readUsageNumber(w.usage_json, 'input_tokens') + readUsageNumber(w.usage_json, 'output_tokens'));
      totalCost += readUsageNumber(w.usage_json, 'cost_usd', 'estimated_cost_usd');
    }
    return { running, completed, waiting, failed, totalTokens, totalCost };
  }, [workers]);

  const activeWorker = workers.find((w) => w.id === detailWorkerId) ?? null;
  const workerEvents = useMemo(
    () => (activeWorker ? events.filter((e) => e.worker_run_id === activeWorker.id) : []),
    [activeWorker, events],
  );

  if (workers.length === 0) {
    return <EmptyState description="当前任务尚未派生 Worker 实例（可能仍在规划确认或为直聊模式）" />;
  }

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <Card size="small">
        <Space wrap size={24}>
          <Statistic title="Worker 总数" value={workers.length} />
          <Statistic title="运行中" value={summary.running} />
          <Statistic title="已完成" value={summary.completed} />
          <Statistic title="等待/暂停" value={summary.waiting} />
          <Statistic title="失败" value={summary.failed} />
        </Space>
      </Card>
      <TaskUsageSummaryCard task={task} workers={workers} />

      {workers.map((w) => {
        const tokens = readUsageNumber(w.usage_json, 'total_tokens')
          || (readUsageNumber(w.usage_json, 'input_tokens') + readUsageNumber(w.usage_json, 'output_tokens'));
        const cost = readUsageNumber(w.usage_json, 'cost_usd', 'estimated_cost_usd');
        const duration = calcWorkerDurationMs(w);
        const isBusy = busyWorkerId === w.id;
        const canPause = ['running', 'queued', 'ready'].includes(w.phase);
        const isPausePending = w.phase === 'pause_requested';
        const canCancel = !['completed', 'failed', 'cancelled', 'timed_out'].includes(w.phase);
        const canRetry = ['failed', 'cancelled', 'paused', 'timed_out', 'blocked_by_dependency'].includes(w.phase);

        return (
          <Card
            key={w.id}
            size="small"
            title={(
              <Space wrap size={6}>
                <Typography.Text strong>{w.title}</Typography.Text>
                <Tag>{w.node_key}</Tag>
                <Tag color="cyan">{w.role_template}</Tag>
                <Tag>计划 v{w.plan_version}</Tag>
              </Space>
            )}
            extra={<StatusTag value={w.phase} />}
          >
            <Space direction="vertical" size={8} className="atp-full-width">
              {isPausePending ? (
                <Alert
                  type="warning"
                  showIcon
                  message="暂停请求已发送（pause_requested），正在等待当前步骤到达安全检查点后停驻。"
                />
              ) : null}
              <Space wrap size={14} style={{ fontSize: 12 }}>
                <span>模型：<strong>{w.actual_model_name || '待路由'}</strong>{w.actual_provider ? ` (${w.actual_provider})` : ''}</span>
                <span>耗时：{formatDuration(duration)}</span>
                <span>工具调用：{w.tool_calls_count} 次</span>
                <span>重试：{w.attempt_no}/{w.max_retries}</span>
                <span>Token：{tokens}</span>
                <span>价目估算：${cost.toFixed(4)}</span>
              </Space>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                开始：{formatDateTime(w.started_at)} · 结束：{formatDateTime(w.finished_at)}
                {w.depends_on_keys.length ? ` · 依赖：${w.depends_on_keys.join(', ')}` : ''}
              </Typography.Text>
              {w.status_reason ? (
                <Alert
                  type={['failed', 'timed_out'].includes(w.phase) ? 'error' : 'info'}
                  showIcon
                  message={w.status_reason}
                />
              ) : null}
              <Space wrap size={8}>
                <Button
                  size="small"
                  icon={<PauseCircleOutlined />}
                  loading={isBusy}
                  disabled={!canPause || isPausePending}
                  onClick={() => onControlWorker(w.id, 'pause')}
                >
                  {isPausePending ? '暂停请求中…' : '暂停'}
                </Button>
                <Button
                  size="small"
                  danger
                  icon={<StopOutlined />}
                  loading={isBusy}
                  disabled={!canCancel}
                  onClick={() => onControlWorker(w.id, 'cancel')}
                >
                  取消
                </Button>
                <Button
                  size="small"
                  type="primary"
                  ghost
                  icon={<RedoOutlined />}
                  loading={isBusy}
                  disabled={!canRetry}
                  onClick={() => onControlWorker(w.id, 'retry')}
                >
                  隔离重试
                </Button>
                <Button size="small" icon={<EyeOutlined />} onClick={() => setDetailWorkerId(w.id)}>
                  详情
                </Button>
              </Space>
            </Space>
          </Card>
        );
      })}

      <Drawer
        width={620}
        open={Boolean(activeWorker)}
        title={activeWorker ? `Worker 详情：${activeWorker.title} (${activeWorker.node_key})` : 'Worker 详情'}
        onClose={() => setDetailWorkerId(null)}
      >
        {activeWorker ? (
          <Space direction="vertical" size={14} className="atp-full-width">
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="Worker ID">#{activeWorker.id}</Descriptions.Item>
              <Descriptions.Item label="关联 Job">{activeWorker.job_id ? `#${activeWorker.job_id}` : '—'}</Descriptions.Item>
              <Descriptions.Item label="角色模板">{activeWorker.role_template}</Descriptions.Item>
              <Descriptions.Item label="阶段状态"><StatusTag value={activeWorker.phase} /></Descriptions.Item>
              <Descriptions.Item label="实际模型">{activeWorker.actual_model_name || '—'}</Descriptions.Item>
              <Descriptions.Item label="实际厂商">{activeWorker.actual_provider || '—'}</Descriptions.Item>
              <Descriptions.Item label="起止时间" span={2}>
                {formatDateTime(activeWorker.started_at)} → {formatDateTime(activeWorker.finished_at)}
              </Descriptions.Item>
              <Descriptions.Item label="状态说明" span={2}>{activeWorker.status_reason || '—'}</Descriptions.Item>
            </Descriptions>
            <Card size="small" title="输入参数 (input_json)">
              <pre className="atp-log-viewer" style={{ maxHeight: 200 }}>{safeJsonStringify(activeWorker.input_json)}</pre>
            </Card>
            <Card size="small" title="输出结果 (output_json)">
              <pre className="atp-log-viewer" style={{ maxHeight: 220 }}>
                {activeWorker.output_json ? safeJsonStringify(activeWorker.output_json) : '尚无输出'}
              </pre>
            </Card>
            <Card size="small" title={`关联事件流 (${workerEvents.length})`}>
              {workerEvents.length === 0 ? (
                <Typography.Text type="secondary">暂无该 Worker 关联事件</Typography.Text>
              ) : (
                <Space direction="vertical" size={6} className="atp-full-width">
                  {workerEvents.map((ev) => (
                    <div key={ev.event_id} style={{ borderBottom: '1px solid var(--atp-border)', paddingBottom: 6 }}>
                      <Space size={6}>
                        <Tag>#{ev.event_id}</Tag>
                        <Tag color="blue">{ev.event_family}</Tag>
                        <Typography.Text type="secondary" style={{ fontSize: 11 }}>{formatDateTime(ev.timestamp)}</Typography.Text>
                      </Space>
                      <pre style={{ margin: '4px 0 0', fontSize: 11, maxHeight: 90, overflow: 'auto' }}>
                        {safeJsonStringify(ev.payload)}
                      </pre>
                    </div>
                  ))}
                </Space>
              )}
            </Card>
          </Space>
        ) : null}
      </Drawer>
    </Space>
  );
}
