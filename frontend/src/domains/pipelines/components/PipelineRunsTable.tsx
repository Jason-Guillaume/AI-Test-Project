/**
 * 流水线运行历史表格：接入服务端分页与状态/关键字筛选，支持超过 50 条历史运行完整翻页与操作。
 */
import { Button, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import type { Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

type Run = Schemas['PipelineRunOut'];

interface PipelineRunsTableProps {
  items: Run[];
  loading: boolean;
  page: number;
  pageSize: number;
  total: number;
  statusFilter?: string;
  keyword?: string;
  onReset: () => void;
  onPageChange: (page: number, pageSize: number) => void;
  onStatusFilterChange: (status?: string) => void;
  onKeywordChange: (keyword: string) => void;
  onInspect: (runId: number) => void;
  onCancel: (jobId: number) => void;
  onRerun: (runId: number) => void;
  onOpenAllure?: (runId: number) => void;
}

export function PipelineRunsTable({
  items, loading, page, pageSize, total, statusFilter, keyword,
  onReset, onPageChange, onStatusFilterChange, onKeywordChange,
  onInspect, onCancel, onRerun, onOpenAllure,
}: PipelineRunsTableProps) {
  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Space wrap>
        <Input.Search
          allowClear
          placeholder="搜索分支 / Commit / 触发人"
          style={{ width: 220 }}
          value={keyword}
          onChange={(e) => onKeywordChange(e.target.value)}
          onSearch={(val) => onKeywordChange(val)}
        />
        <Select
          allowClear
          style={{ width: 150 }}
          placeholder="筛选执行状态"
          value={statusFilter}
          onChange={onStatusFilterChange}
          options={[
            { value: 'queued', label: '排队中' },
            { value: 'running', label: '运行中' },
            { value: 'succeeded', label: '成功' },
            { value: 'failed', label: '失败' },
            { value: 'cancelled', label: '已取消' },
            { value: 'timed_out', label: '已超时' },
          ]}
        />
      </Space>

      <Table
        size="small"
        rowKey="id"
        loading={loading}
        dataSource={items}
        scroll={{ x: 960 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          pageSizeOptions: ['10', '20', '50'],
          showTotal: (t) => `共 ${t} 条运行记录`,
          onChange: onPageChange,
        }}
        locale={{ emptyText: keyword || statusFilter ? (
          <Button type="link" onClick={onReset}>
            未找到匹配的运行，清空筛选
          </Button>
        ) : '暂无本地流水线运行记录' }}
        columns={[
          { title: '运行编号', dataIndex: 'id', width: 85, render: (v: number) => `#${v}` },
          { title: '版本', dataIndex: 'version_number', width: 65, render: (v: number) => `v${v}` },
          { title: '触发来源', dataIndex: 'trigger_source', width: 95, render: (v: string) => <Tag>{v}</Tag> },
          {
            title: '分支 / Commit',
            width: 170,
            render: (_, run) => `${run.branch} @ ${(run.resolved_commit_sha || 'local').slice(0, 7)}`,
          },
          { title: '状态', dataIndex: 'status', width: 95, render: (value: string) => <StatusTag value={value} /> },
          {
            title: '测试汇总',
            width: 130,
            render: (_, run) => {
              const s = (run.canonical_summary_json || {}) as Record<string, unknown>;
              if (typeof s.total !== 'number') return '-';
              return `${s.passed ?? 0}/${s.total} (${String(s.pass_rate_display ?? 'N/A')})`;
            },
          },
          {
            title: 'Allure',
            width: 90,
            render: (_, run) =>
              run.allure_report_status ? (
                <Tag color={run.allure_report_status === 'published' ? 'blue' : 'orange'}>{run.allure_report_status}</Tag>
              ) : '-',
          },
          { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (value: number) => formatDuration(value) },
          { title: '创建时间', dataIndex: 'created_at', width: 155, render: (value: string) => formatDateTime(value) },
          {
            title: '操作',
            width: 220,
            render: (_, run) => (
              <Space wrap size={4}>
                <Button size="small" type="link" onClick={() => onInspect(run.id)}>步骤和日志</Button>
                {run.allure_version_id && onOpenAllure ? (
                  <Button size="small" type="link" onClick={() => onOpenAllure(run.id)}>Allure</Button>
                ) : null}
                {['queued', 'running'].includes(run.status) ? (
                  <Popconfirm title="取消此运行？" onConfirm={() => onCancel(run.job_id)}>
                    <Button size="small" type="link" danger>取消</Button>
                  </Popconfirm>
                ) : null}
                {run.status === 'failed' ? (
                  <Button size="small" type="link" onClick={() => onRerun(run.id)}>失败重跑</Button>
                ) : null}
              </Space>
            ),
          },
        ]}
      />
    </Space>
  );
}
