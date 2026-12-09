/**
 * 任务分片与覆盖率监控面板：
 * - 展示每个分片的范围、资产数、Token 估算、状态、关联产物（保留已成功产物）与错误原因；
 * - 展示覆盖率进度条、成功/失败/等待/运行中/跳过统计与未覆盖警示（严禁将截断误报为完成）；
 * - 支持服务端分页查看逐资产账本（按状态筛选）及「仅重试失败分片」。
 */
import { RedoOutlined, ReloadOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Card, Progress, Segmented, Space, Statistic, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  contextManifestApi,
  type TaskPartitionAssetRow,
  type TaskPartitionSummary,
} from '../api/contextManifestApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { getErrorMessage } from '@/shared/api/httpClient';
import { formatDateTime } from '@/shared/lib/formatters';

interface TaskPartitionsPanelProps {
  projectId: number;
  taskId: number;
  onSelectArtifact?: (artifactId: number) => void;
  onRefreshAll?: () => void;
}

const ASSET_STATUS_OPTIONS = [
  { label: '全部', value: '' },
  { label: '已处理', value: 'analyzed' },
  { label: '失败', value: 'failed' },
  { label: '等待中', value: 'pending' },
  { label: '运行中', value: 'running' },
  { label: '跳过/过期', value: 'skipped' },
];

export function TaskPartitionsPanel({
  projectId, taskId, onSelectArtifact, onRefreshAll,
}: TaskPartitionsPanelProps) {
  const { message } = App.useApp();
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const partitionsQuery = useQuery({
    queryKey: ['superagent', projectId, 'task-partitions', taskId, statusFilter, page, pageSize],
    queryFn: () =>
      contextManifestApi.getTaskPartitions(projectId, taskId, {
        status: statusFilter || undefined,
        page,
        page_size: pageSize,
      }),
    refetchInterval: 8_000,
  });

  const retryMutation = useMutation({
    mutationFn: (partitionIds?: string[]) =>
      contextManifestApi.retryFailedPartitions(projectId, taskId, partitionIds),
    onSuccess: (res) => {
      message.success(
        `已重排 ${res.retried_partition_ids.length} 个失败分片，保留 ${res.preserved_partition_ids.length} 个已完成分片产物`,
      );
      void partitionsQuery.refetch();
      onRefreshAll?.();
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  if (partitionsQuery.isPending) return <LoadingState tip="正在加载分片与覆盖率账本…" />;
  if (partitionsQuery.isError) return <ErrorState error={partitionsQuery.error} onRetry={partitionsQuery.refetch} />;

  const data = partitionsQuery.data;
  if (!data || !data.partitioned) {
    return (
      <EmptyState description="当前任务未触发大规模分片（资产数量在单轮内联范围内），可在「上下文」标签查看全部授权资产。" />
    );
  }

  const merge = data.merge_result;
  const coveragePct = merge ? Math.round((merge.coverage_ratio ?? 0) * 1000) / 10 : 0;
  const failedPartitions = data.partitions.filter((p) => ['failed', 'timed_out', 'cancelled'].includes(p.status));

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <Card
        size="small"
        title="覆盖率汇总与分片控制"
        extra={
          <Space size={6}>
            <Button size="small" icon={<ReloadOutlined />} onClick={() => void partitionsQuery.refetch()}>刷新</Button>
            {failedPartitions.length > 0 ? (
              <Button
                size="small"
                type="primary"
                icon={<RedoOutlined />}
                loading={retryMutation.isPending}
                onClick={() => retryMutation.mutate(undefined)}
              >
                仅重试失败分片 ({failedPartitions.length})
              </Button>
            ) : null}
          </Space>
        }
      >
        <Space direction="vertical" size={10} className="atp-full-width">
          {merge?.incomplete_coverage ? (
            <Alert
              type="warning"
              showIcon
              message={`覆盖未完成：尚有 ${merge.uncovered_total} / ${merge.total_assets} 项资产未完成分析（失败 ${merge.failed_count}、等待 ${merge.pending_count}、运行中 ${merge.running_count}、跳过 ${merge.skipped_count}）`}
              description={merge.summary || '请点击「仅重试失败分片」补齐遗漏资产；已成功分片的产物将被完整保留。'}
            />
          ) : (
            <Alert
              type="success"
              showIcon
              message={`全部 ${data.total_assets} 项资产已完成分片处理（覆盖率 ${coveragePct}%）`}
            />
          )}

          <Progress
            percent={coveragePct}
            status={merge?.failed_count ? 'exception' : merge?.is_complete ? 'success' : 'active'}
            format={(pct) => `${pct ?? 0}% (${merge?.analyzed_count ?? 0}/${data.total_assets})`}
          />

          <Space wrap size={20}>
            <Statistic title="总资产" value={data.total_assets} />
            <Statistic title="分片数" value={data.total_partitions} />
            <Statistic title="已处理" value={merge?.analyzed_count ?? 0} />
            <Statistic title="失败" value={merge?.failed_count ?? 0} valueStyle={{ color: merge?.failed_count ? '#cf1322' : undefined }} />
            <Statistic title="运行中" value={merge?.running_count ?? 0} />
            <Statistic title="等待中" value={merge?.pending_count ?? 0} />
          </Space>
        </Space>
      </Card>

      <Card size="small" title={`分片任务列表 (${data.partitions.length})`}>
        <Table<TaskPartitionSummary>
          size="small"
          rowKey="partition_id"
          pagination={false}
          dataSource={data.partitions}
          columns={[
            { title: '分片 ID', dataIndex: 'partition_id', width: 120 },
            { title: '类型', dataIndex: 'resource_type', width: 110, render: (v: string) => <Tag color="blue">{v}</Tag> },
            { title: '资产数', dataIndex: 'item_count', width: 72 },
            { title: '状态', dataIndex: 'status', width: 96, render: (v: string) => <StatusTag value={v} /> },
            { title: '重试次数', dataIndex: 'attempt_no', width: 76 },
            {
              title: '已保留产物',
              dataIndex: 'artifact_id',
              width: 100,
              render: (aid: number | null) =>
                aid && onSelectArtifact ? (
                  <Button size="small" type="link" style={{ padding: 0 }} onClick={() => onSelectArtifact(aid)}>
                    产物 #{aid}
                  </Button>
                ) : (aid ? `#${aid}` : '—'),
            },
            { title: '遗漏/失败原因', dataIndex: 'error_reason', ellipsis: true, render: (v: string) => v || '—' },
            {
              title: '操作',
              key: 'action',
              width: 90,
              render: (_: unknown, row) =>
                ['failed', 'timed_out', 'cancelled'].includes(row.status) ? (
                  <Button
                    size="small"
                    type="link"
                    style={{ padding: 0 }}
                    loading={retryMutation.isPending}
                    onClick={() => retryMutation.mutate([row.partition_id])}
                  >
                    重试
                  </Button>
                ) : null,
            },
          ]}
        />
      </Card>

      <Card
        size="small"
        title={`逐资产处理账本 (${data.assets_total})`}
        extra={
          <Segmented
            size="small"
            value={statusFilter}
            onChange={(v) => { setStatusFilter(String(v)); setPage(1); }}
            options={ASSET_STATUS_OPTIONS}
          />
        }
      >
        <Table<TaskPartitionAssetRow>
          size="small"
          rowKey="asset_key"
          dataSource={data.assets}
          pagination={{
            current: page,
            pageSize,
            total: data.assets_total,
            showSizeChanger: true,
            pageSizeOptions: ['20', '50', '100'],
            showTotal: (t) => `共 ${t} 项资产`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps); },
          }}
          columns={[
            { title: '资产键', dataIndex: 'asset_key', width: 150 },
            { title: '分片', dataIndex: 'partition_id', width: 110 },
            { title: '状态', dataIndex: 'status', width: 92, render: (v: string) => <StatusTag value={v} /> },
            { title: '遗漏/失败原因', dataIndex: 'error_reason', ellipsis: true, render: (v: string) => v || '—' },
            { title: '更新时间', dataIndex: 'updated_at', width: 150, render: (v: string | null) => formatDateTime(v) },
          ]}
        />
        {data.selection_digest ? (
          <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
            Manifest 摘要：{data.selection_digest.slice(0, 16)}
          </Typography.Text>
        ) : null}
      </Card>
    </Space>
  );
}
