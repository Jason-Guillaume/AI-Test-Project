/**
 * 用例运行详情：自动部分实时刷新、手工结果逐条登记、完成运行、失败重跑、从真实失败创建缺陷；
 * 历史测试计划产生的运行只读展示，不再提供计划编辑或重新执行计划。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Drawer, Popconfirm, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { executionApi } from '@/domains/test-management/api/executionApi';
import { ManualResultModal } from '@/domains/test-management/components/ManualResultModal';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { TestResultOut } from '@/shared/api/types';
import { ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

const MODE_LABELS: Record<string, { label: string; color: string }> = {
  manual: { label: '手工', color: 'blue' },
  auto: { label: '自动', color: 'cyan' },
  dedicated: { label: '需专业执行器', color: 'default' },
  evidence: { label: '代码结果证据', color: 'purple' },
};

interface CaseRunDrawerProps {
  projectId: number;
  runId: number | null;
  onClose: () => void;
  onRunChange?: (runId: number) => void;
}

export function CaseRunDrawer({ projectId, runId, onClose, onRunChange }: CaseRunDrawerProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [recording, setRecording] = useState<TestResultOut | null>(null);
  const runQuery = useQuery({
    queryKey: ['project', projectId, 'case-run', runId],
    queryFn: () => executionApi.getRun(projectId, runId!),
    enabled: Boolean(runId),
    refetchInterval: (q) => (q.state.data && !q.state.data.finished_at && q.state.data.job_id ? 2000 : false),
  });
  const run = runQuery.data;
  const resultsQuery = useQuery({
    queryKey: ['project', projectId, 'case-run-results', runId, run?.total_count, run?.status],
    queryFn: () => executionApi.listRunResults(projectId, runId!),
    enabled: Boolean(runId),
    refetchInterval: run && !run.finished_at && run.job_id ? 2000 : false,
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-run', runId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'case-run-results', runId] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'execution-records'] });
  };
  const complete = useMutation({
    mutationFn: () => executionApi.completeRun(projectId, runId!),
    onSuccess: (r) => { message.success(`运行已完成：${r.status}`); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const rerun = useMutation({
    mutationFn: () => executionApi.rerunFailed(projectId, runId!),
    onSuccess: (r) => { message.success(`已发起失败重跑 #${r.id}`); onRunChange?.(r.id); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const defect = useMutation({
    mutationFn: (row: TestResultOut) => httpClient.post(`/projects/${projectId}/defects`, {
      title: `【用例失败】${row.case_title}`.slice(0, 200), actual_result: row.actual_result || row.error_message,
      linked_case_id: row.case_id ?? undefined, linked_run_id: row.run_id, linked_result_id: row.id,
    }).then((r) => r.data as { defect_key: string }),
    onSuccess: (d) => message.success(`已创建缺陷 ${d.defect_key}`),
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const isCaseRun = run?.run_type === 'case_run';
  const open = !run?.finished_at;
  const pendingManual = (resultsQuery.data ?? []).filter((r) => r.metrics_json?.mode === 'manual' && r.status === 'unexecuted').length;

  return (
    <Drawer title={run?.name ?? '运行详情'} width="min(960px, 100vw)" open={Boolean(runId)} onClose={onClose} destroyOnHidden
      extra={(
        <Space>
          {isCaseRun && open ? (
            <Popconfirm title={pendingManual ? `仍有 ${pendingManual} 条手工结果未登记，完成后将记为未执行` : '确认完成本次运行？'}
              onConfirm={() => complete.mutate()}>
              <Button type="primary" loading={complete.isPending}>完成运行</Button>
            </Popconfirm>
          ) : null}
          {run?.finished_at && (run.failed_count > 0 || run.blocked_count > 0) ? (
            <Button loading={rerun.isPending} onClick={() => rerun.mutate()}>重跑失败用例</Button>
          ) : null}
        </Space>
      )}>
      {runQuery.isError ? <ErrorState error={runQuery.error} onRetry={runQuery.refetch} /> : null}
      {run ? (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          {run.plan_id ? <Alert type="info" showIcon message={`历史测试计划 #${run.plan_id} 产生的运行（只读）`} /> : null}
          {run.status === 'incomplete' ? <Alert type="warning" showIcon message="存在未执行的目标，本次运行不计为通过" /> : null}
          <Descriptions size="small" column={3} bordered>
            <Descriptions.Item label="结论"><StatusTag value={run.status} /></Descriptions.Item>
            <Descriptions.Item label="通过 / 总数">{`${run.passed_count} / ${run.total_count}`}</Descriptions.Item>
            <Descriptions.Item label="失败 / 阻塞 / 未执行">{`${run.failed_count} / ${run.blocked_count} / ${run.unexecuted_count}`}</Descriptions.Item>
            <Descriptions.Item label="开始">{formatDateTime(run.started_at)}</Descriptions.Item>
            <Descriptions.Item label="结束">{run.finished_at ? formatDateTime(run.finished_at) : '进行中'}</Descriptions.Item>
            <Descriptions.Item label="环境">{run.environment_id ? `#${run.environment_id}` : '未指定'}</Descriptions.Item>
          </Descriptions>
          <Table<TestResultOut>
            rowKey="id" size="small" loading={resultsQuery.isFetching} dataSource={resultsQuery.data} pagination={{ pageSize: 50 }}
            scroll={{ x: 820 }} locale={{ emptyText: run.job_id && open ? '自动执行中…' : '暂无结果' }}
            columns={[
              { title: '用例', render: (_, r) => (
                <Space direction="vertical" size={0}>
                  <Typography.Text>{r.case_title}</Typography.Text>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {String(r.metrics_json?.case_key ?? '')}{r.metrics_json?.case_version ? ` · v${String(r.metrics_json.case_version)}` : ''}
                    {r.attempt_no > 1 || !r.is_final ? ` · 第 ${r.attempt_no} 次尝试${r.is_final ? '（最终）' : ''}` : ''}
                  </Typography.Text>
                </Space>
              ) },
              { title: '方式', width: 110, render: (_, r) => {
                const m = MODE_LABELS[String(r.metrics_json?.mode ?? '')];
                return m ? <Tag color={m.color}>{m.label}</Tag> : <Tag>—</Tag>;
              } },
              { title: '结果', width: 90, render: (_, r) => <StatusTag value={r.status} /> },
              { title: '耗时', width: 80, render: (_, r) => formatDuration(r.duration_ms) },
              { title: '实际结果 / 说明', ellipsis: true, render: (_, r) => r.error_message || r.actual_result || '—' },
              { title: '操作', width: 150, render: (_, r) => (
                <Space size={0}>
                  {isCaseRun && open && r.metrics_json?.mode === 'manual' ? (
                    <Button type="link" size="small" onClick={() => setRecording(r)}>{r.status === 'unexecuted' ? '登记结果' : '修改'}</Button>
                  ) : null}
                  {['failed', 'error', 'blocked'].includes(r.status) ? (
                    <Button type="link" size="small" loading={defect.isPending} onClick={() => defect.mutate(r)}>创建缺陷</Button>
                  ) : null}
                </Space>
              ) },
            ]}
          />
        </Space>
      ) : null}
      {runId ? (
        <ManualResultModal projectId={projectId} runId={runId} result={recording} onClose={() => setRecording(null)} onSaved={refresh} />
      ) : null}
    </Drawer>
  );
}
