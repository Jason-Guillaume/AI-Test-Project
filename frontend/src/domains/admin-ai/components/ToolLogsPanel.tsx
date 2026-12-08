/**
 * 工具调用审计日志服务端分页面板：支持多条件筛选、服务端分页与会话/审批/MCP 深链接跳转。
 */
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Input, Select, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { adminAiApi, type ToolExecutionLogOut, type ToolLogsPagedParams } from '../api/adminAiApi';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

export function ToolLogsPanel({
  projectId,
  onTotalChange,
}: {
  projectId: number;
  onTotalChange?: (total: number) => void;
}) {
  const navigate = useNavigate();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [toolNameInput, setToolNameInput] = useState('');
  const [traceIdInput, setTraceIdInput] = useState('');
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [sourceFilter, setSourceFilter] = useState<string | undefined>(undefined);
  const [appliedToolName, setAppliedToolName] = useState<string | undefined>(undefined);
  const [appliedTraceId, setAppliedTraceId] = useState<string | undefined>(undefined);

  const queryParams: ToolLogsPagedParams = {
    page,
    page_size: pageSize,
    ...(appliedToolName ? { tool_name: appliedToolName } : {}),
    ...(appliedTraceId ? { trace_id: appliedTraceId } : {}),
    ...(statusFilter ? { status: statusFilter } : {}),
    ...(sourceFilter ? { tool_source: sourceFilter } : {}),
  };

  const logsQuery = useQuery({
    queryKey: ['admin', 'tool-logs-paged', projectId, queryParams],
    queryFn: async () => {
      const res = await adminAiApi.listToolLogsPaged(projectId, queryParams);
      onTotalChange?.(res.total);
      return res;
    },
    enabled: Boolean(projectId),
  });

  const applySearch = () => {
    setPage(1);
    setAppliedToolName(toolNameInput.trim() || undefined);
    setAppliedTraceId(traceIdInput.trim() || undefined);
  };

  const resetFilters = () => {
    setToolNameInput('');
    setTraceIdInput('');
    setAppliedToolName(undefined);
    setAppliedTraceId(undefined);
    setStatusFilter(undefined);
    setSourceFilter(undefined);
    setPage(1);
  };

  const items = logsQuery.data?.items ?? [];
  const total = logsQuery.data?.total ?? 0;

  return (
    <Card
      size="small"
      title={
        <Space wrap>
          <Input
            size="small"
            allowClear
            placeholder="工具名称 (tool_name)"
            style={{ width: 170 }}
            value={toolNameInput}
            onChange={(e) => setToolNameInput(e.target.value)}
            onPressEnter={applySearch}
          />
          <Select
            size="small"
            allowClear
            placeholder="状态"
            style={{ width: 120 }}
            value={statusFilter}
            onChange={(val) => {
              setStatusFilter(val);
              setPage(1);
            }}
            options={[
              { value: 'succeeded', label: '成功 (succeeded)' },
              { value: 'failed', label: '失败 (failed)' },
              { value: 'timeout', label: '超时 (timeout)' },
              { value: 'denied', label: '拒绝 (denied)' },
              { value: 'pending_approval', label: '待审批' },
            ]}
          />
          <Select
            size="small"
            allowClear
            placeholder="来源"
            style={{ width: 120 }}
            value={sourceFilter}
            onChange={(val) => {
              setSourceFilter(val);
              setPage(1);
            }}
            options={[
              { value: 'platform', label: '平台内置' },
              { value: 'mcp', label: 'MCP 远程' },
            ]}
          />
          <Input
            size="small"
            allowClear
            placeholder="Trace ID 精确匹配"
            style={{ width: 180 }}
            value={traceIdInput}
            onChange={(e) => setTraceIdInput(e.target.value)}
            onPressEnter={applySearch}
          />
          <Button size="small" type="primary" icon={<SearchOutlined />} onClick={applySearch}>
            查询
          </Button>
          <Button size="small" onClick={resetFilters}>
            重置
          </Button>
        </Space>
      }
      extra={
        <Button size="small" icon={<ReloadOutlined />} loading={logsQuery.isFetching} onClick={() => void logsQuery.refetch()}>
          刷新日志
        </Button>
      }
    >
      {logsQuery.isError ? (
        <ErrorState error={logsQuery.error} onRetry={logsQuery.refetch} />
      ) : logsQuery.isPending ? (
        <LoadingState tip="正在加载工具调用审计日志..." />
      ) : items.length === 0 ? (
        <EmptyState description="当前筛选条件下暂无工具调用审计日志" />
      ) : (
        <Table<ToolExecutionLogOut>
          size="small"
          rowKey="id"
          loading={logsQuery.isFetching}
          dataSource={items}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50', '100'],
            showTotal: (t) => `共 ${t} 条调用记录`,
            onChange: (nextPage, nextSize) => {
              setPage(nextPage);
              setPageSize(nextSize);
            },
          }}
          columns={[
            { title: '工具名称', dataIndex: 'tool_name', width: 170 },
            {
              title: '来源',
              dataIndex: 'tool_source',
              width: 90,
              render: (v: string, r) =>
                r.mcp_server_id ? (
                  <Button size="small" type="link" onClick={() => navigate(`/admin/mcp?resource=${r.mcp_server_id}`)}>
                    MCP #{r.mcp_server_id}
                  </Button>
                ) : (
                  <Tag>{v}</Tag>
                ),
            },
            { title: '状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
            { title: '耗时', dataIndex: 'duration_ms', width: 85, render: (v: number) => formatDuration(v) },
            {
              title: '参数摘要 / 错误',
              ellipsis: true,
              render: (_, r) =>
                r.error_message ? (
                  <Typography.Text type="danger">{r.error_message}</Typography.Text>
                ) : (
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {safeJsonStringify(r.args_summary, 0).slice(0, 120)}
                  </Typography.Text>
                ),
            },
            {
              title: '关联入口',
              width: 150,
              render: (_, r) => (
                <Space size={4} wrap>
                  {r.session_id ? (
                    <Button size="small" type="link" onClick={() => navigate(`/workspace/ai/workbench?sessionId=${r.session_id}`)}>
                      会话 #{r.session_id}
                    </Button>
                  ) : null}
                  {r.approval_id ? (
                    <Button size="small" type="link" onClick={() => navigate('/workspace/ai/inbox')}>
                      审批 #{r.approval_id}
                    </Button>
                  ) : null}
                  {!r.session_id && !r.approval_id ? <Typography.Text type="secondary">-</Typography.Text> : null}
                </Space>
              ),
            },
            {
              title: 'Trace ID',
              dataIndex: 'trace_id',
              width: 130,
              ellipsis: true,
              render: (v: string) =>
                v ? (
                  <Button
                    size="small"
                    type="link"
                    onClick={() => {
                      setTraceIdInput(v);
                      setAppliedTraceId(v);
                      setPage(1);
                    }}
                  >
                    <Typography.Text code>{v}</Typography.Text>
                  </Button>
                ) : '-',
            },
            { title: '调用时间', dataIndex: 'created_at', width: 160, render: (v: string) => formatDateTime(v) },
          ]}
        />
      )}
    </Card>
  );
}
