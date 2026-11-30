/**
 * 自动化执行历史页面。
 *
 * 完整展示当前流水线 MCP 构建记录以及已归档的云效 Flow / Dagu 历史记录与报告链接。
 */
import { Form, Input, Select, Space, Tag, Tooltip } from 'antd';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { automationApi } from '@/features/automation/api/automation';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { PageContainer } from '@/shared/ui/PageState';
import { ResourceTable, type PaginationState } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import {
  ProjectRequired,
  ReportLink,
  StatusTag,
  providerLabel,
} from '@/pages/console/AutomationCenter/shared';
import type { AutomationExecution } from '@/features/automation/contracts';

/** 执行历史列表。 */
export function ConsoleAutomationHistoryPage() {
  const { currentProjectId } = useConsoleScope();
  const [pagination, setPagination] = useState<PaginationState>({ page: 1, page_size: 20 });
  const [filters, setFilters] = useState<{
    automation_project_id?: number;
    status?: string;
    branch?: string;
    environment_name?: string;
    provider_type?: string;
    pipeline_id?: string;
  }>({});

  const projects = useQuery({
    queryKey: ['automation-projects', currentProjectId],
    queryFn: () => automationApi.listProjects(currentProjectId!),
    enabled: currentProjectId != null,
  });

  const listQuery = useQuery({
    queryKey: ['automation-executions', currentProjectId, pagination, filters],
    queryFn: () => automationApi.listExecutions(currentProjectId!, { ...pagination, ...filters }),
    enabled: currentProjectId != null,
  });

  return (
    <PageContainer>
      <ProjectRequired projectId={currentProjectId} />
      <Form
        layout="inline"
        style={{ marginBottom: 16 }}
        onValuesChange={(_value, all) => {
          setFilters(all);
          setPagination((current) => ({ ...current, page: 1 }));
        }}
      >
        <Form.Item name="automation_project_id">
          <Select
            allowClear
            placeholder="自动化项目"
            style={{ width: 180 }}
            options={(projects.data?.items || []).map((item) => ({
              value: item.id,
              label: item.name,
            }))}
          />
        </Form.Item>
        <Form.Item name="status">
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 140 }}
            options={[
              { value: 'PENDING', label: '等待中' },
              { value: 'RUNNING', label: '执行中' },
              { value: 'SUCCESS', label: '成功' },
              { value: 'FAILED', label: '失败' },
              { value: 'CANCELLED', label: '已取消' },
              { value: 'TIMEOUT', label: '超时' },
              { value: 'UNVERIFIED', label: '待核对' },
            ]}
          />
        </Form.Item>
        <Form.Item name="branch">
          <Select
            allowClear
            placeholder="分支"
            style={{ width: 140 }}
            options={[
              ...new Set((listQuery.data?.items || []).map((item) => item.branch).filter(Boolean)),
            ].map((value) => ({ value, label: value }))}
          />
        </Form.Item>
        <Form.Item name="environment_name">
          <Select
            allowClear
            placeholder="环境"
            style={{ width: 140 }}
            options={[
              ...new Set(
                (listQuery.data?.items || []).map((item) => item.environment_name).filter(Boolean),
              ),
            ].map((value) => ({ value, label: value }))}
          />
        </Form.Item>
        <Form.Item name="provider_type">
          <Select
            allowClear
            placeholder="来源平台"
            style={{ width: 160 }}
            options={[
              { value: 'MCP', label: '流水线 MCP' },
              { value: 'YUNXIAO', label: '云效 Flow（历史）' },
              { value: 'DAGU', label: 'Dagu（历史）' },
              { value: 'LEGACY', label: '历史平台' },
            ]}
          />
        </Form.Item>
        <Form.Item name="pipeline_id">
          <Input allowClear placeholder="远端任务 / Job" style={{ width: 190 }} />
        </Form.Item>
      </Form>
      <ResourceTable
        rowKey={(row) => row.id}
        loading={listQuery.isFetching}
        dataSource={listQuery.data?.items || []}
        total={listQuery.data?.total || 0}
        pagination={pagination}
        onPaginationChange={setPagination}
        columns={[
          sequenceColumn<AutomationExecution>({
            page: pagination.page,
            pageSize: pagination.page_size,
          }),
          { title: '项目', dataIndex: 'automation_project_name' },
          {
            title: '连接 / 平台',
            render: (_v, row: AutomationExecution) =>
              row.provider_type === 'MCP' ? (
                <Tag color="geekblue">{row.integration_config_name || '流水线 MCP'}</Tag>
              ) : (
                <Tag>{providerLabel(row.provider_type)}</Tag>
              ),
          },
          { title: '远端任务', dataIndex: 'pipeline_id', ellipsis: true },
          {
            title: '队列 / 构建标识',
            render: (_v, row: AutomationExecution) => {
              const label = row.external_build_number
                ? `#${row.external_build_number}`
                : row.external_queue_id
                  ? `Q:${row.external_queue_id}`
                  : row.pipeline_run_id || '-';
              return row.external_run_url && label !== '-' ? (
                <a href={row.external_run_url} target="_blank" rel="noreferrer">
                  {label}
                </a>
              ) : (
                label
              );
            },
          },
          { title: '分支', dataIndex: 'branch' },
          { title: '环境', dataIndex: 'environment_name' },
          {
            title: '状态',
            render: (_v, row: AutomationExecution) => (
              <Space size={4}>
                <StatusTag status={row.status} />
                {row.sync_stopped && row.provider_type !== 'MCP' && (
                  <Tooltip title={row.error_message || '原平台已下线，已停止同步'}>
                    <Tag>已停止同步</Tag>
                  </Tooltip>
                )}
              </Space>
            ),
          },
          {
            title: '耗时',
            dataIndex: 'duration_ms',
            render: (value: number | null) =>
              value == null ? '-' : `${Math.round(value / 1000)} 秒`,
          },
          {
            title: '时间',
            dataIndex: 'created_at',
            render: (value: string) => new Date(value).toLocaleString(),
          },
          {
            title: '报告',
            dataIndex: 'report_id',
            render: (reportId: number | null) => <ReportLink reportId={reportId} />,
          },
        ]}
      />
    </PageContainer>
  );
}
