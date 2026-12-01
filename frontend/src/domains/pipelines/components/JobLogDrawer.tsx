import { useQuery } from '@tanstack/react-query';
import { Button, Drawer, Select, Space, Typography } from 'antd';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { pipelinesApi } from '../api/pipelinesApi';
import { LogViewer } from '@/shared/components/LogViewer';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDuration } from '@/shared/lib/formatters';

export function JobLogDrawer({ projectId, runId, onClose }: { projectId: number; runId: number; onClose: () => void }) {
  const [selectedStep, setSelectedStep] = useState<string>();
  const [offset, setOffset] = useState(0);
  const run = useQuery({
    queryKey: ['project', projectId, 'pipeline-run', runId],
    queryFn: () => pipelinesApi.getRun(projectId, runId),
    refetchInterval: (query) => ['queued', 'running'].includes(query.state.data?.status ?? '') ? 2000 : false,
  });
  const steps = run.data?.steps ?? [];
  const step = steps.find((item) => item.step_key === selectedStep) ?? steps[0];
  const logs = useQuery({
    queryKey: ['project', projectId, 'pipeline-run', runId, 'logs', step?.step_key, offset],
    queryFn: () => pipelinesApi.stepLog(projectId, runId, step!.step_key, offset),
    enabled: Boolean(step),
    refetchInterval: ['queued', 'running'].includes(run.data?.status ?? '') ? 2000 : false,
  });

  return (
    <Drawer title={`流水线运行 #${runId}`} open onClose={onClose} width="min(760px, 100vw)">
      {run.isPending && <LoadingState />}
      {run.isError && <ErrorState error={run.error} onRetry={run.refetch} />}
      {run.data && <div className="atp-page-shell">
        <Space wrap>
          <StatusTag value={run.data.status} />
          <Typography.Text>{formatDuration(run.data.duration_ms)}</Typography.Text>
          {run.data.report_id && <Link to="/workspace/reports">查看报告和 Allure</Link>}
        </Space>
        {step ? <>
          <Select aria-label="运行步骤" value={step.step_key}
            onChange={(key) => { setSelectedStep(key); setOffset(0); }}
            options={steps.map((item) => ({
              value: item.step_key, label: <Space>{item.name || item.step_key} <StatusTag value={item.status} /></Space>,
            }))} />
          {logs.isError ? <ErrorState title="日志暂不可用" error={logs.error} onRetry={logs.refetch} /> : (
            <LogViewer lines={(logs.data?.content ?? '').split(/\r?\n/).filter(Boolean).map((message) => ({ message }))} />
          )}
          <Space wrap>
            <Button disabled={offset === 0} onClick={() => setOffset(0)}>回到开头</Button>
            <Button disabled={!logs.data?.has_more} onClick={() => setOffset(logs.data!.next_offset)}>下一段日志</Button>
          </Space>
        </> : <EmptyState description="等待执行器创建运行步骤" />}
      </div>}
    </Drawer>
  );
}
