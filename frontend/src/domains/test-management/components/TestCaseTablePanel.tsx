/**
 * 测试用例列表与筛选面板：包含关键词检索、审核状态筛选、批量审核/归档与单条操作。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { TestCaseOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface TestCaseTablePanelProps {
  projectId: number;
  items: TestCaseOut[];
  loading: boolean;
  reviewFilter?: string;
  selectedIds: number[];
  onKeywordChange: (value: string) => void;
  onReviewFilterChange: (value: string | undefined) => void;
  onSelectedIdsChange: (ids: number[]) => void;
  onEditCase: (testCase: TestCaseOut) => void;
}

export function TestCaseTablePanel({
  projectId,
  items,
  loading,
  reviewFilter,
  selectedIds,
  onKeywordChange,
  onReviewFilterChange,
  onSelectedIdsChange,
  onEditCase,
}: TestCaseTablePanelProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const batchDeleteMutation = useMutation({
    mutationFn: () => testManagementApi.batchDeleteCases(projectId, selectedIds),
    onSuccess: () => {
      message.success(`已归档 ${selectedIds.length} 条用例到回收站`);
      onSelectedIdsChange([]);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Card size="small">
      <div className="atp-toolbar">
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索用例标题"
            style={{ width: 220 }}
            onSearch={onKeywordChange}
          />
          <Select
            allowClear
            placeholder="审核状态"
            style={{ width: 130 }}
            value={reviewFilter}
            onChange={onReviewFilterChange}
            options={[
              { value: 'draft', label: '草稿' },
              { value: 'pending', label: '待审核' },
              { value: 'approved', label: '已通过' },
              { value: 'rejected', label: '已驳回' },
            ]}
          />
        </Space>
        {selectedIds.length > 0 ? (
          <Space>
            <Tag color="blue">已选 {selectedIds.length} 项</Tag>
            <Button
              size="small"
              onClick={() =>
                void testManagementApi
                  .batchUpdateCases(projectId, { case_ids: selectedIds, review_status: 'approved' })
                  .then(() => {
                    message.success('已批量审核通过');
                    onSelectedIdsChange([]);
                    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                  })
              }
            >
              批量通过
            </Button>
            <Popconfirm title="确认批量归档选中用例？" onConfirm={() => batchDeleteMutation.mutate()}>
              <Button size="small" danger loading={batchDeleteMutation.isPending}>
                批量归档
              </Button>
            </Popconfirm>
          </Space>
        ) : null}
      </div>

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={items}
        rowSelection={{
          selectedRowKeys: selectedIds,
          onChange: (keys) => onSelectedIdsChange(keys as number[]),
        }}
        columns={[
          { title: '用例标题', dataIndex: 'title', ellipsis: true },
          { title: '类型', dataIndex: 'case_type', width: 90, render: (v: string) => <Tag>{v}</Tag> },
          { title: '优先级', dataIndex: 'priority', width: 80, render: (v: string) => <StatusTag value={v} /> },
          { title: '审核状态', dataIndex: 'review_status', width: 95, render: (v: string) => <StatusTag value={v} /> },
          { title: '版本', dataIndex: 'version', width: 65, render: (v: number) => `v${v}` },
          { title: '更新时间', dataIndex: 'updated_at', width: 155, render: (v: string) => formatDateTime(v) },
          {
            title: '操作',
            width: 140,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" onClick={() => onEditCase(r)}>
                  编辑/审核
                </Button>
                <Popconfirm
                  title="确认归档该用例到回收站？"
                  onConfirm={() =>
                    void testManagementApi.archiveCase(projectId, r.id).then(() => {
                      message.success('已移入回收站');
                      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
                    })
                  }
                >
                  <Button size="small" type="link" danger>
                    归档
                  </Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    </Card>
  );
}
