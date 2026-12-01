/**
 * 流水线运行历史表格：支持查看只读日志、取消运行中任务与失败重跑。
 */
import { FileTextOutlined, RedoOutlined, StopOutlined } from '@ant-design/icons';
import { Button, Space, Table, Tag } from 'antd';
import type { ExecutionJobOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface PipelineRunsTableProps {
  items: ExecutionJobOut[];
  loading: boolean;
  defaultPipelineId?: number;
  onViewLog: (job: ExecutionJobOut) => void;
  onCancelJob: (jobId: number) => void;
  onRerunPipeline: (pipelineId: number) => void;
}

export function PipelineRunsTable({
  items,
  loading,
  defaultPipelineId,
  onViewLog,
  onCancelJob,
  onRerunPipeline,
}: PipelineRunsTableProps) {
  return (
    <Table
      size="small"
      rowKey="id"
      loading={loading}
      dataSource={items}
      columns={[
        { title: '任务 ID', dataIndex: 'id', width: 80 },
        { title: '任务类型', dataIndex: 'job_type', width: 130, render: (v: string) => <Tag>{v}</Tag> },
        { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
        { title: '进度', dataIndex: 'progress', width: 80, render: (v: number) => `${v}%` },
        { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
        {
          title: '操作',
          width: 220,
          render: (_, r) => (
            <Space size={4}>
              <Button size="small" type="link" icon={<FileTextOutlined />} onClick={() => onViewLog(r)}>
                只读日志
              </Button>
              {r.status === 'running' || r.status === 'queued' ? (
                <Button
                  size="small"
                  type="link"
                  danger
                  icon={<StopOutlined />}
                  onClick={() => onCancelJob(r.id)}
                >
                  取消
                </Button>
              ) : null}
              {r.status === 'failed' && defaultPipelineId !== undefined ? (
                <Button
                  size="small"
                  type="link"
                  icon={<RedoOutlined />}
                  onClick={() => onRerunPipeline(defaultPipelineId)}
                >
                  重跑
                </Button>
              ) : null}
            </Space>
          ),
        },
      ]}
    />
  );
}
