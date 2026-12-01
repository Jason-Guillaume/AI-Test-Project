/**
 * 流水线任务只读执行日志抽屉：展示任务生命周期事件、错误详情与执行进度。
 */
import { Drawer } from 'antd';
import type { ExecutionJobOut } from '@/shared/api/types';
import { LogViewer } from '@/shared/components/LogViewer';
import { formatDateTime } from '@/shared/lib/formatters';

interface JobLogDrawerProps {
  job: ExecutionJobOut | null;
  onClose: () => void;
}

export function JobLogDrawer({ job, onClose }: JobLogDrawerProps) {
  return (
    <Drawer
      title={job ? `只读执行日志 · 任务 #${job.id}` : '只读执行日志'}
      open={Boolean(job)}
      onClose={onClose}
      width={760}
    >
      {job ? (
        <LogViewer
          height={440}
          lines={[
            {
              timestamp: formatDateTime(job.created_at),
              level: 'INFO',
              message: `任务创建：${job.job_type} (状态: ${job.status})`,
            },
            ...(job.started_at
              ? [
                  {
                    timestamp: formatDateTime(job.started_at),
                    level: 'INFO' as const,
                    message: '本地受控执行器开始运行阶段任务...',
                  },
                ]
              : []),
            ...(job.error_message
              ? [
                  {
                    timestamp: formatDateTime(job.finished_at),
                    level: 'ERROR' as const,
                    message: job.error_message,
                  },
                ]
              : []),
            {
              timestamp: formatDateTime(job.finished_at ?? job.created_at),
              level: 'DEBUG',
              message: `执行进度：${job.progress}% · 重试次数：${job.retry_count}/${job.max_retries} · 超时：${job.timeout_seconds}s`,
            },
          ]}
        />
      ) : null}
    </Drawer>
  );
}
