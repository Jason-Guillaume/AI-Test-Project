import { useQuery } from '@tanstack/react-query';
import { Button, Drawer, Select, Space, Tag, Typography } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { AuthExpiredError, authorizedFetch, readEventStream } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import { pipelinesApi } from '../api/pipelinesApi';
import { appendLogChunk, createIncrementalLogBuffer, LogViewer, type IncrementalLogBuffer } from '@/shared/components/LogViewer';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDuration } from '@/shared/lib/formatters';

const ACTIVE_STATUSES = new Set(['queued', 'running']);
const TAIL_WINDOW_BYTES = 1_500_000;
type AttemptItem = Schemas['PipelineAttemptOut'] & { retry_reason?: string | null };

function isAuthExpiredError(error: unknown): boolean {
  return error instanceof AuthExpiredError || Boolean((error as { isAuthExpired?: boolean } | null)?.isAuthExpired);
}

export function JobLogDrawer({ projectId, runId, onClose }: { projectId: number; runId: number; onClose: () => void }) {
  const [selectedStep, setSelectedStep] = useState<string>();
  const [logBuffer, setLogBuffer] = useState<IncrementalLogBuffer>(() => createIncrementalLogBuffer());
  const [logError, setLogError] = useState<unknown>(null);
  const [reloadTick, setReloadTick] = useState(0);
  const [choice, setChoice] = useState<{ key: string; attempt: number }>();
  const [following, setFollowing] = useState(true);
  const [fallback, setFallback] = useState(false);
  const [tailTrimmed, setTailTrimmed] = useState(false);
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
  const attempts = (step?.attempts ?? []) as AttemptItem[];
  const key = `${projectId}/${runId}/${stepKey}`;
  const attempt = choice?.key === key ? choice.attempt : attempts.at(-1)?.attempt;
  const current = attempts.find((item) => item.attempt === attempt);
  const currentSizeBytes = current?.size_bytes ?? 0;
  const isLive = ACTIVE_STATUSES.has(current?.status ?? step?.status ?? '');
  const logPath = `/api/v1/projects/${projectId}/pipeline-runs/${runId}/steps/${encodeURIComponent(stepKey ?? '')}/logs`;
  const query = attempt ? `attempt=${attempt}` : '';

  async function download() {
    try {
      const response = await authorizedFetch(`${logPath}/download?${query}`);
      if (!response.ok) throw new Error('下载日志失败');
      const link = document.createElement('a');
      link.href = URL.createObjectURL(await response.blob());
      link.download = `run_${runId}_${stepKey}_${attempt ?? 'latest'}.log`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) { setLogError(error); }
  }

  const handleReload = useCallback(() => {
    cursorRef.current = 0;
    setTailTrimmed(false);
    setLogBuffer(createIncrementalLogBuffer());
    setLogError(null);
    setReloadTick((v) => v + 1);
  }, []);

  useEffect(() => {
    cursorRef.current = 0;
    setTailTrimmed(false);
    setLogBuffer(createIncrementalLogBuffer());
    setLogError(null);
  }, [projectId, runId, stepKey, attempt]);

  useEffect(() => {
    if (!stepKey) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    let done = false;
    let failures = 0;
    setFallback(false);

    if (!isLive && cursorRef.current === 0 && currentSizeBytes > TAIL_WINDOW_BYTES) {
      cursorRef.current = currentSizeBytes - TAIL_WINDOW_BYTES;
      setTailTrimmed(true);
    }

    function accept(page: Schemas['LogPageOut']) {
      if (signal.aborted) return;
      if (page.offset !== cursorRef.current) throw new Error('日志偏移变化，请重新加载');
      setLogError(null);
      if (page.content) setLogBuffer((prev) => appendLogChunk(prev, page.content));
      cursorRef.current = page.next_offset;
    }

    async function read() {
      if (signal.aborted || !stepKey) return;
      let reconnectRequested = false;
      try {
        if (isLive && failures < 3) {
          const response = await authorizedFetch(`${logPath}/stream?offset=${cursorRef.current}&${query}`, { signal });
          await readEventStream(response, ({ event, data }) => {
            if (signal.aborted) return;
            if (event === 'log') accept(JSON.parse(data));
            if (event === 'done') done = true;
            if (event === 'reconnect') { reconnectRequested = true; done = true; failures = 0; }
            if (event === 'reset') { done = true; handleReload(); }
            if (event === 'denied') { done = true; setLogError(new Error('日志访问权限已失效')); }
          });
          if (reconnectRequested && !signal.aborted) {
            done = false;
            timer = setTimeout(read, 0);
            return;
          }
          if (!done) throw new Error('连接中断');
        } else {
          const page = await pipelinesApi.stepLog(projectId, runId, stepKey, cursorRef.current, 65536, attempt, signal);
          accept(page);
          if (!signal.aborted && (isLive || page.has_more)) timer = setTimeout(read, page.has_more ? 0 : 2000);
        }
      } catch (error) {
        if (signal.aborted) return;
        if (isAuthExpiredError(error) || !isLive || failures >= 5) { setLogError(error); return; }
        setFallback(true);
        timer = setTimeout(read, Math.min(500 * 2 ** failures++, 4000));
      }
    }
    void read();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [projectId, runId, stepKey, isLive, reloadTick, attempt, currentSizeBytes, logPath, query, handleReload]);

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
            {isLive && <Tag color="processing">{fallback ? '正在重连或分页读取' : '实时日志输出中'}</Tag>}
            {run.data.report_id && <Link to={`/workspace/reports?report=${run.data.report_id}`}>查看报告和 Allure</Link>}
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
                {attempts.length > 0 && <Select aria-label="执行尝试" value={attempt}
                  onChange={(value) => setChoice({ key, attempt: value })}
                  options={attempts.map((item) => ({ value: item.attempt, label: (
                    <Space>
                      第 {item.attempt} 次 <StatusTag value={item.status} />
                      {item.retry_reason ? <Typography.Text type="secondary">（{item.retry_reason}）</Typography.Text> : null}
                    </Space>
                  ) }))} />}
                <Button size="small" onClick={() => setFollowing(!following)}>{following ? '暂停跟随' : '自动跟随'}</Button>
                <Button size="small" onClick={download}>下载完整日志</Button>
                <Button size="small" onClick={handleReload}>
                  重新加载
                </Button>
              </Space>
              <Typography.Text type="secondary">
                仅显示最近一万行，最多约两百万字符。{tailTrimmed && '已从末尾 1.5MB 窗口加载，完整日志请下载。'}
                {current?.truncated && '原始输出已截断。'}{current?.retry_reason ? ` 重试原因：${current.retry_reason}。` : ''}
                {current?.error_message}
              </Typography.Text>
              {logError ? (
                <ErrorState title="日志暂不可用" error={logError} onRetry={handleReload} />
              ) : (
                <LogViewer lines={lines} height={420} autoFollow={isLive && following} />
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
