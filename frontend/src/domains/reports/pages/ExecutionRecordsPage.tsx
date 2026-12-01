import { useQuery } from '@tanstack/react-query';
import { Card, Drawer, Table } from 'antd';
import type { TablePaginationConfig } from 'antd';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { reportsApi } from '../api/reportsApi';
import { httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { Paginated, TestRunOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ExecutionRecordsPage() {
  const { projectId } = useWorkspace();
  const [page, setPage] = useState(1);
  const [active, setActive] = useState<TestRunOut>();
  const runs = useQuery({
    queryKey: ['project', projectId, 'execution-records', page],
    queryFn: () => httpClient.get<Paginated<TestRunOut>>(`/projects/${projectId}/test-runs`, {
      params: { page, page_size: 20 },
    }).then((res) => res.data),
    enabled: Boolean(projectId),
  });
  const results = useQuery({
    queryKey: queryKeys.testManagement.runResults(projectId ?? 0, active?.id ?? 0),
    queryFn: () => reportsApi.listRunResults(projectId!, active!.id),
    enabled: Boolean(projectId && active),
  });
  const pagination: TablePaginationConfig = {
    current: page, pageSize: 20, total: runs.data?.total, onChange: setPage, showSizeChanger: false,
  };

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader title="执行记录" subtitle="查看项目测试运行和逐条结果。" extra={<Link to="/workspace/reports">查看报告</Link>} />
      {runs.isError ? <ErrorState error={runs.error} onRetry={runs.refetch} /> : (
        <Card size="small">
          <Table rowKey="id" size="small" dataSource={runs.data?.items} loading={runs.isFetching}
            pagination={pagination} scroll={{ x: 700 }} locale={{ emptyText: '暂无测试运行，可从套件与计划发起执行' }}
            columns={[
              { title: '名称', render: (_, run) => <button type="button" className="atp-text-button" onClick={() => setActive(run)}>{run.name}</button> },
              { title: '状态', render: (_, run) => <StatusTag value={run.status} /> },
              { title: '通过 / 总数', render: (_, run) => `${run.passed_count} / ${run.total_count}` },
              { title: '耗时', render: (_, run) => formatDuration(run.duration_ms) },
              { title: '创建时间', render: (_, run) => formatDateTime(run.created_at) },
            ]} />
        </Card>
      )}
      <Drawer title={active?.name ?? '执行明细'} width="min(720px, 100vw)" open={Boolean(active)} onClose={() => setActive(undefined)}>
        {results.isError ? <ErrorState error={results.error} onRetry={results.refetch} /> : (
          <Table rowKey="id" size="small" loading={results.isFetching} dataSource={results.data}
            locale={{ emptyText: '暂无执行结果' }} columns={[
              { title: '状态', render: (_, result) => <StatusTag value={result.status} /> },
              { title: '耗时', render: (_, result) => formatDuration(result.duration_ms) },
              { title: '错误详情', dataIndex: 'error_message' },
            ]} />
        )}
      </Drawer>
    </div>
  );
}
