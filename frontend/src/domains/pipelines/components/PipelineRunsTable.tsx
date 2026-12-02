/**
 * 流水线运行历史表格：支持按触发来源与状态筛选，展示分支/Commit SHA、权威通过率、Allure 状态及操作入口。
 */
import { Button, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useMemo, useState } from 'react';
import type { Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

type Run = Schemas['PipelineRunOut'];

interface PipelineRunsTableProps {
  items: Run[];
  loading: boolean;
  onInspect: (runId: number) => void;
  onCancel: (jobId: number) => void;
  onRerun: (runId: number) => void;
  onOpenAllure?: (runId: number) => void;
}

export function PipelineRunsTable({
  items,
  loading,
  onInspect,
  onCancel,
  onRerun,
  onOpenAllure,
}: PipelineRunsTableProps) {
  const [sourceFilter, setSourceFilter] = useState<string | undefined>();
  const [statusFilter, setStatusFilter] = useState<string | undefined>();

  const filtered = useMemo(
    () =>
      items.filter(
        (r) =>
          (!sourceFilter || r.trigger_source === sourceFilter) &&
          (!statusFilter || r.status === statusFilter),
      ),
    [items, sourceFilter, statusFilter],
  );

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Space wrap>
        <Select
          allowClear
          style={{ width: 150 }}
          placeholder="筛选触发来源"
          value={sourceFilter}
          onChange={setSourceFilter}
          options={[
            { value: 'manual', label: '手动触发' },
            { value: 'schedule', label: '定时触发' },
            { value: 'rerun', label: '失败重跑' },
            { value: 'agent', label: 'Agent 触发' },
          ]}
        />
        <Select
          allowClear
          style={{ width: 150 }}
          placeholder="筛选执行状态"
          value={statusFilter}
          onChange={setStatusFilter}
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
        dataSource={filtered}
        scroll={{ x: 960 }}
        locale={{ emptyText: '暂无本地流水线运行记录' }}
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
              ) : (
                '-'
              ),
          },
          { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (value: number) => formatDuration(value) },
          { title: '创建时间', dataIndex: 'created_at', width: 155, render: (value: string) => formatDateTime(value) },
          {
            title: '操作',
            width: 220,
            render: (_, run) => (
              <Space wrap size={4}>
                <Button size="small" type="link" onClick={() => onInspect(run.id)}>
                  步骤和日志
                </Button>
                {run.allure_version_id && onOpenAllure && (
                  <Button size="small" type="link" onClick={() => onOpenAllure(run.id)}>
                    Allure
                  </Button>
                )}
                {['queued', 'running'].includes(run.status) && (
                  <Popconfirm title="取消此运行？" onConfirm={() => onCancel(run.job_id)}>
                    <Button size="small" type="link" danger>
                      取消
                    </Button>
                  </Popconfirm>
                )}
                {run.status === 'failed' && (
                  <Button size="small" type="link" onClick={() => onRerun(run.id)}>
                    失败重跑
                  </Button>
                )}
              </Space>
            ),
          },
        ]}
      />
    </Space>
  );
}
