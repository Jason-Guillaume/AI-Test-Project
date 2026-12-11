import { useQuery } from '@tanstack/react-query';
import { Button, Drawer, Select, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { pipelinesApi } from '../api/pipelinesApi';
import { appendLogChunk, createIncrementalLogBuffer, LogViewer, type IncrementalLogBuffer } from '@/shared/components/LogViewer';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDuration } from '@/shared/lib/formatters';

const ACTIVE_STATUSES = new Set(['queued', 'running']);

export function JobLogDrawer({ projectId, runId, onClose }: { projectId: number; runId: number; onClose: () => void }) {
  const [selectedStep, setSelectedStep] = useState<string>();
  const [logBuffer, setLogBuffer] = useState<IncrementalLogBuffer>(() => createIncrementalLogBuffer());
  const [logError, setLogError] = useState<unknown>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const cursorRef = useRef(0);

  const run = useQuery({
    queryKey: ['project', projectId, 'pipeline-run', runId],
    queryFn: () => pipelinesApi.getRun(projectId, runId),
    refetchInterval: (query) => (ACTIVE_STATUSES.has(query.state.data?.status ?? '') ? 1500 : false),
  });

  const steps = useMemo(() => run.data?.steps ?? [], [run.data?.steps]);
  const step = useMemo(() => {
    if (selectedStep) {
      return steps.find((item) => item.step_key === selectedStep) ?? steps[0];
    }
    return (
      steps.find((item) => item.status === 'running') ??
      steps.find((item) => item.status === 'failed' || item.status === 'timed_out') ??
      steps[0]
    );
  }, [selectedStep, steps]);

  const stepKey = step?.step_key;
  const isLive = ACTIVE_STATUSES.has(run.data?.status ?? '') || ACTIVE_STATUSES.has(step?.status ?? '');

  const handleReload = useCallback(() => {
    cursorRef.current = 0;
    setLogBuffer(createIncrementalLogBuffer());
    setLogError(null);
    setReloadTick((v) => v + 1);
  }, []);

  useEffect(() => {
    cursorRef.current = 0;
    setLogBuffer(createIncrementalLogBuffer());
    setLogError(null);
  }, [projectId, runId, stepKey]);

  useEffect(() => {
    if (!stepKey) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const pullNext = async () => {
      try {
        let nextCursor = cursorRef.current;
        let hasMore = true;
        let loops = 0;
        while (hasMore && !cancelled && loops < 16) {
          const page = await pipelinesApi.stepLog(projectId, runId, stepKey, nextCursor);
          if (cancelled) return;
          setLogError(null);
          if (page.content) {
            const reset = nextCursor === 0;
            const chunk = page.content;
            setLogBuffer((prev) => appendLogChunk(reset ? createIncrementalLogBuffer() : prev, chunk));
          }
          nextCursor = page.next_offset;
          cursorRef.current = nextCursor;
          hasMore = page.has_more;
          loops += 1;
        }
        if (!cancelled && (isLive || hasMore)) {
          timer = setTimeout(() => void pullNext(), hasMore ? 150 : 1000);
        }
      } catch (err) {
        if (!cancelled) {
          setLogError(err);
          if (isLive) {
            timer = setTimeout(() => void pullNext(), 2000);
          }
        }
      }
    };

    void pullNext();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [projectId, runId, stepKey, isLive, reloadTick]);

  const lines = useMemo(
    () => (logBuffer.pendingTail ? [...logBuffer.lines, { message: logBuffer.pendingTail }] : logBuffer.lines),
    [logBuffer],
  );

  return (
    <Drawer title={`流水线运行 #${runId}`} open onClose={onClose} width="min(760px, 100vw)">
      {run.isPending && <LoadingState />}
      {run.isError && <ErrorState error={run.error} onRetry={run.refetch} />}
      {run.data && (
        <div className="atp-page-shell">
          <Space wrap>
            <StatusTag value={run.data.status} />
            <Typography.Text>{formatDuration(run.data.duration_ms)}</Typography.Text>
            {isLive && <Tag color="processing">实时日志输出中</Tag>}
            {run.data.report_id && <Link to="/workspace/reports">查看报告和 Allure</Link>}
          </Space>
          {step ? (
            <>
              <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
                <Select
                  aria-label="运行步骤"
                  style={{ minWidth: 260 }}
                  value={step.step_key}
                  onChange={(key) => setSelectedStep(key)}
                  options={steps.map((item) => ({
                    value: item.step_key,
                    label: (
                      <Space>
                        {item.name || item.step_key} <StatusTag value={item.status} />
                      </Space>
                    ),
                  }))}
                />
                <Button size="small" onClick={handleReload}>
                  重新加载
                </Button>
              </Space>
              {logError ? (
                <ErrorState title="日志暂不可用" error={logError} onRetry={handleReload} />
              ) : (
                <LogViewer lines={lines} height={420} autoFollow={isLive} />
              )}
            </>
          ) : (
            <EmptyState description="等待执行器创建运行步骤" />
          )}
        </div>
      )}
    </Drawer>
  );
}
