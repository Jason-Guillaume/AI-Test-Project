/**
 * Mock 命中日志标签页组件：接入服务端分页与多维度筛选（规则、方法、状态码、路径与时间窗）。
 */
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, DatePicker, Input, InputNumber, Popconfirm, Select, Space, Table, Tag } from 'antd';
import type { Dayjs } from 'dayjs';
import { useState } from 'react';
import { mockingApi, type MockLogsPagedParams } from '../api/mockingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { MockCallLogOut, MockRuleOut } from '@/shared/api/types';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

interface LogFilters {
  rule_id?: number;
  method?: string;
  response_status?: number;
  path?: string;
  dateRange?: [Dayjs | null, Dayjs | null] | null;
}

export function MockLogsTab({ projectId, rules }: { projectId: number; rules: MockRuleOut[] }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [draftFilters, setDraftFilters] = useState<LogFilters>({});
  const [appliedFilters, setAppliedFilters] = useState<LogFilters>({});

  const queryParams: MockLogsPagedParams = {
    page,
    page_size: pageSize,
    rule_id: appliedFilters.rule_id ?? null,
    method: appliedFilters.method ?? null,
    response_status: appliedFilters.response_status ?? null,
    path: appliedFilters.path?.trim() || null,
    start_at: appliedFilters.dateRange?.[0]?.toISOString() ?? null,
    end_at: appliedFilters.dateRange?.[1]?.toISOString() ?? null,
  };

  const logsQuery = useQuery({
    queryKey: [...queryKeys.mocking.logs(projectId), 'paged', queryParams] as const,
    queryFn: () => mockingApi.listLogsPaged(projectId, queryParams),
    enabled: Boolean(projectId),
  });

  const clearLogsMutation = useMutation({
    mutationFn: () => mockingApi.clearLogs(projectId),
    onSuccess: () => {
      message.success('命中日志已清空');
      setPage(1);
      void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.logs(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const applySearch = () => {
    setPage(1);
    setAppliedFilters(draftFilters);
  };

  const resetFilters = () => {
    setDraftFilters({});
    setAppliedFilters({});
    setPage(1);
  };

  if (logsQuery.isPending) return <LoadingState tip="正在加载 Mock 命中日志..." />;
  if (logsQuery.isError) return <ErrorState error={logsQuery.error} onRetry={logsQuery.refetch} />;

  const items = logsQuery.data?.items ?? [];
  const total = logsQuery.data?.total ?? 0;
  const ruleNameMap = new Map(rules.map((r) => [r.id, r.name]));

  return (
    <Space direction="vertical" className="atp-full-width" size={10}>
      <Space wrap>
        <Select
          allowClear
          size="small"
          placeholder="筛选规则"
          style={{ width: 170 }}
          value={draftFilters.rule_id}
          onChange={(v) => setDraftFilters((prev) => ({ ...prev, rule_id: v }))}
          options={rules.map((r) => ({ value: r.id, label: r.name }))}
        />
        <Select
          allowClear
          size="small"
          placeholder="HTTP 方法"
          style={{ width: 115 }}
          value={draftFilters.method}
          onChange={(v) => setDraftFilters((prev) => ({ ...prev, method: v }))}
          options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((m) => ({ value: m, label: m }))}
        />
        <InputNumber
          size="small"
          min={100}
          max={599}
          precision={0}
          placeholder="状态码"
          style={{ width: 95 }}
          value={draftFilters.response_status}
          onChange={(v) => setDraftFilters((prev) => ({ ...prev, response_status: v ?? undefined }))}
        />
        <Input
          allowClear
          size="small"
          placeholder="路径关键词"
          style={{ width: 180 }}
          value={draftFilters.path}
          onChange={(e) => setDraftFilters((prev) => ({ ...prev, path: e.target.value }))}
          onPressEnter={applySearch}
        />
        <DatePicker.RangePicker
          size="small"
          showTime
          value={draftFilters.dateRange}
          onChange={(range) => setDraftFilters((prev) => ({ ...prev, dateRange: range }))}
        />
        <Button size="small" type="primary" icon={<SearchOutlined />} onClick={applySearch}>查询</Button>
        <Button size="small" onClick={resetFilters}>重置</Button>
        <Button size="small" icon={<ReloadOutlined />} loading={logsQuery.isFetching} onClick={() => void logsQuery.refetch()}>刷新</Button>
        <Popconfirm title="确认清空项目全部 Mock 命中日志？" onConfirm={() => clearLogsMutation.mutate()}>
          <Button size="small" danger loading={clearLogsMutation.isPending}>清空命中日志</Button>
        </Popconfirm>
      </Space>

      {items.length === 0 ? (
        <EmptyState description="暂无符合条件的 Mock 命中日志" />
      ) : (
        <Table<MockCallLogOut>
          size="small"
          rowKey="id"
          loading={logsQuery.isFetching}
          dataSource={items}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 条命中日志`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage);
              setPageSize(nextSize);
            },
          }}
          expandable={{
            expandedRowRender: (record) => (
              <Space direction="vertical" size={4} style={{ width: '100%' }}>
                <div><strong>请求头：</strong>{safeJsonStringify(record.request_headers ?? {}, 0)}</div>
                <div><strong>请求体：</strong>{record.request_body || '-'}</div>
              </Space>
            ),
          }}
          columns={[
            { title: '方法', dataIndex: 'method', width: 85, render: (v: string) => <MethodTag method={v} /> },
            { title: '请求路径', dataIndex: 'path', ellipsis: true },
            {
              title: '命中规则',
              dataIndex: 'rule_id',
              width: 170,
              ellipsis: true,
              render: (id: number | null | undefined) => (id ? <Tag color="blue">{ruleNameMap.get(id) ?? `#${id}`}</Tag> : <Tag>未命中 (404)</Tag>),
            },
            { title: '响应状态', dataIndex: 'response_status', width: 95, render: (v: number) => <Tag color={v >= 400 ? 'warning' : 'success'}>{v}</Tag> },
            { title: '命中时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
          ]}
        />
      )}
    </Space>
  );
}
