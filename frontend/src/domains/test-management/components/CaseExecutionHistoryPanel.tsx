/**
 * 用例执行历史：直接运行结果与已绑定代码自动化测试的结果（不可变快照），以及按覆盖策略推导的业务状态。
 */
import { useQuery } from '@tanstack/react-query';
import { Alert, Space, Table, Tag, Typography } from 'antd';
import { DERIVED_STATUS_LABELS, executionApi, type CaseHistoryResult } from '@/domains/test-management/api/executionApi';
import { ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

const RUN_TYPE_LABEL: Record<string, string> = {
  case_run: '用例运行', ci_import: '结果导入', ci: '流水线', local_pipeline: '流水线', api: '接口执行', plan: '历史计划',
};

export function CaseExecutionHistoryPanel({ projectId, caseId, onOpenRun }: { projectId: number; caseId: number; onOpenRun?: (runId: number) => void }) {
  const history = useQuery({
    queryKey: ['project', projectId, 'case-history', caseId],
    queryFn: () => executionApi.caseHistory(projectId, caseId),
  });
  if (history.isError) return <ErrorState error={history.error} onRetry={history.refetch} />;
  const derived = DERIVED_STATUS_LABELS[history.data?.derived_status ?? 'no_evidence'];
  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space>
        <Typography.Text>业务状态：</Typography.Text>
        <Tag color={derived?.color}>{derived?.label ?? history.data?.derived_status}</Tag>
      </Space>
      {history.data ? <Alert type="info" showIcon message={history.data.coverage_policy} /> : null}
      <Table<CaseHistoryResult> rowKey="result_id" size="small" loading={history.isFetching} dataSource={history.data?.results}
        pagination={{ pageSize: 10 }} locale={{ emptyText: '暂无执行记录' }}
        columns={[
          { title: '运行', render: (_, r) => (
            onOpenRun ? <button type="button" className="atp-text-button" onClick={() => onOpenRun(r.run_id)}>{r.run_name}</button> : r.run_name
          ) },
          { title: '来源', width: 100, render: (_, r) => RUN_TYPE_LABEL[r.run_type] ?? r.run_type },
          { title: '结果', width: 120, render: (_, r) => (
            <Space size={4}>
              <StatusTag value={r.status} />
              {!r.is_final ? <Tag>重试 #{r.attempt_no}</Tag> : null}
            </Space>
          ) },
          { title: '用例版本', width: 80, render: (_, r) => (r.case_version ? `v${r.case_version}` : '—') },
          { title: '耗时', width: 80, render: (_, r) => formatDuration(r.duration_ms) },
          { title: '时间', width: 160, render: (_, r) => formatDateTime(r.created_at) },
          { title: '说明', ellipsis: true, dataIndex: 'error_message' },
        ]} />
    </Space>
  );
}
