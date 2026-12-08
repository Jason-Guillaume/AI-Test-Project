/**
 * 数据工厂操作历史标签页组件：展示模板 CRUD 与数据池生成、导入、清理历史记录。
 */
import { ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Select, Space, Table, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { dataFactoryApi, type DataHistoryOut } from '../api/dataFactoryApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

const ACTION_LABEL_MAP: Record<string, { label: string; color: string }> = {
  'data_factory.pool.generate': { label: '批量造数', color: 'blue' },
  'data_factory.pool.import': { label: '导入数据池', color: 'cyan' },
  'data_factory.pool.cleanup': { label: '清理数据池', color: 'orange' },
  'data_factory.template.create': { label: '创建模板', color: 'green' },
  'data_factory.template.update': { label: '更新模板', color: 'geekblue' },
  'data_factory.template.clone': { label: '克隆模板', color: 'purple' },
  'data_factory.template.delete': { label: '删除模板', color: 'red' },
};

export function DataFactoryHistoryTab({ projectId }: { projectId: number }) {
  const [actionFilter, setActionFilter] = useState<string>('all');

  const historyQuery = useQuery({
    queryKey: ['project', projectId, 'data-factory', 'history'] as const,
    queryFn: () => dataFactoryApi.listHistory(projectId),
    enabled: Boolean(projectId),
  });

  const rows = useMemo(() => {
    const items = historyQuery.data ?? [];
    if (actionFilter === 'all') return items;
    return items.filter((item) => item.action === actionFilter);
  }, [historyQuery.data, actionFilter]);

  if (historyQuery.isPending) return <LoadingState tip="正在加载数据工厂历史记录..." />;
  if (historyQuery.isError) return <ErrorState error={historyQuery.error} onRetry={historyQuery.refetch} />;

  return (
    <Space direction="vertical" className="atp-full-width" size={10}>
      <Space wrap>
        <Select
          size="small"
          style={{ width: 180 }}
          value={actionFilter}
          onChange={setActionFilter}
          options={[
            { value: 'all', label: '全部操作类型' },
            ...Object.entries(ACTION_LABEL_MAP).map(([value, meta]) => ({ value, label: meta.label })),
          ]}
        />
        <Button size="small" icon={<ReloadOutlined />} loading={historyQuery.isFetching} onClick={() => void historyQuery.refetch()}>
          刷新历史
        </Button>
        <Typography.Text type="secondary">共 {rows.length} 条记录</Typography.Text>
      </Space>

      {rows.length === 0 ? (
        <EmptyState description="暂无匹配的数据工厂历史记录" />
      ) : (
        <Table<DataHistoryOut>
          size="small"
          rowKey="id"
          loading={historyQuery.isFetching}
          dataSource={rows}
          pagination={{ pageSize: 10, showSizeChanger: true, showTotal: (t) => `共 ${t} 条` }}
          columns={[
            {
              title: '操作类型',
              dataIndex: 'action',
              width: 120,
              render: (v: string) => {
                const meta = ACTION_LABEL_MAP[v];
                return <Tag color={meta?.color ?? 'default'}>{meta?.label ?? v}</Tag>;
              },
            },
            { title: '操作人', dataIndex: 'actor_username', width: 120 },
            { title: '操作摘要', dataIndex: 'summary', ellipsis: true },
            {
              title: '明细',
              dataIndex: 'detail',
              width: 240,
              ellipsis: true,
              render: (v: Record<string, unknown> | null | undefined) => (v ? safeJsonStringify(v, 0) : '-'),
            },
            { title: '时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          ]}
        />
      )}
    </Space>
  );
}
