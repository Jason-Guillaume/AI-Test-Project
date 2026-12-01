import { Button, Popconfirm, Space, Table } from 'antd';
import type { Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

type Run = Schemas['PipelineRunOut'];

export function PipelineRunsTable({ items, loading, onInspect, onCancel, onRerun }: {
  items: Run[];
  loading: boolean;
  onInspect: (runId: number) => void;
  onCancel: (jobId: number) => void;
  onRerun: (runId: number) => void;
}) {
  return (
    <Table size="small" rowKey="id" loading={loading} dataSource={items} scroll={{ x: 730 }}
      locale={{ emptyText: '暂无本地流水线运行记录' }}
      columns={[
        { title: '运行编号', dataIndex: 'id' },
        { title: '发布版本', dataIndex: 'version_number' },
        { title: '状态', dataIndex: 'status', render: (value: string) => <StatusTag value={value} /> },
        { title: '耗时', dataIndex: 'duration_ms', render: (value: number) => formatDuration(value) },
        { title: '创建时间', dataIndex: 'created_at', render: (value: string) => formatDateTime(value) },
        { title: '操作', render: (_, run) => (
          <Space wrap>
            <Button size="small" type="link" onClick={() => onInspect(run.id)}>步骤和日志</Button>
            {['queued', 'running'].includes(run.status) && <Popconfirm title="取消此运行？" onConfirm={() => onCancel(run.job_id)}>
              <Button size="small" type="link" danger>取消</Button>
            </Popconfirm>}
            {run.status === 'failed' && <Button size="small" type="link" onClick={() => onRerun(run.id)}>从失败步骤重跑</Button>}
          </Space>
        ) },
      ]} />
  );
}
