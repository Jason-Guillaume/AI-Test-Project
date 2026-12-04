/**
 * 回收站 - 已归档测试用例服务端分页恢复标签页。
 */
import { UndoOutlined } from '@ant-design/icons';
import { useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Table, Tag } from 'antd';
import { useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { formatDateTime } from '@/shared/lib/formatters';

export function RecycleArchivedCasesTab({
  projectId,
  onRestored,
  onTotalChange,
}: {
  projectId: number;
  onRestored: () => void;
  onTotalChange?: (total: number) => void;
}) {
  const { message } = App.useApp();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const archivedCasesQuery = useQuery({
    queryKey: queryKeys.testManagement.cases(projectId, { archived_only: true, page, pageSize }),
    queryFn: async () => {
      const res = await testManagementApi.listCases(projectId, { page, page_size: pageSize, archived_only: true });
      onTotalChange?.(res.total);
      return res;
    },
    enabled: Boolean(projectId),
  });

  const restoreCase = useMutation({
    mutationFn: (caseId: number) => testManagementApi.restoreCase(projectId, caseId),
    onSuccess: () => {
      message.success('归档测试用例已恢复');
      onRestored();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Table
      size="small"
      rowKey="id"
      loading={archivedCasesQuery.isFetching}
      dataSource={archivedCasesQuery.data?.items ?? []}
      pagination={{
        current: page,
        pageSize,
        total: archivedCasesQuery.data?.total ?? 0,
        showSizeChanger: true,
        showTotal: (t) => `共 ${t} 条归档用例`,
        onChange: (nextPage, nextSize) => {
          setPage(nextSize !== pageSize ? 1 : nextPage);
          setPageSize(nextSize);
        },
      }}
      columns={[
        { title: '用例标题', dataIndex: 'title' },
        { title: '优先级', dataIndex: 'priority', width: 85, render: (v: string) => <Tag>{v}</Tag> },
        { title: '归档时间', dataIndex: 'archived_at', width: 165, render: (v: string | null) => formatDateTime(v) },
        {
          title: '操作',
          width: 100,
          render: (_, r) => (
            <Popconfirm title="确认恢复该测试用例？" onConfirm={() => restoreCase.mutate(r.id)}>
              <Button size="small" type="link" icon={<UndoOutlined />} loading={restoreCase.isPending}>
                恢复
              </Button>
            </Popconfirm>
          ),
        },
      ]}
    />
  );
}
