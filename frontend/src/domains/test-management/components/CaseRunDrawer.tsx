/**
 * 用例运行详情：区分作业执行完成与手工完结、展示未完成预览确认、不可变版本与受控附件下载、失败提缺陷与重跑。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Drawer, Dropdown, Popconfirm, Space, Table, Tag, Typography } from 'antd';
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
    queryKey: ['project', projectId, 'case-run-results', runId, run?.total_count, run?.status, run?.version],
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
    mutationFn: async (mode: 'original_manifest' | 'current_version') => {
      if (mode === 'current_version') {
        const failedIds = Array.from(new Set(rows.filter((r) => r.is_final && r.case_id && ['failed', 'error', 'blocked'].includes(r.status)).map((r) => r.case_id!)));
        const fresh = await executionApi.previewRun(projectId, {
          case_ids: failedIds, environment_id: run?.environment_id ?? null, link_ids: [],
          execution_mode: 'serial', max_concurrency: 4, timeout_seconds: 15,
        });
        return executionApi.rerunFailed(projectId, runId!, { mode, environment_id: run?.environment_id ?? null, preview_digest: fresh.preview_digest });
      }
      return executionApi.rerunFailed(projectId, runId!, { mode });
    },
    onSuccess: (r, mode) => { message.success(`已按${mode === 'original_manifest' ? '原不可变清单' : '当前最新版本'}发起失败重跑 #${r.id}`); onRunChange?.(r.id); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const defect = useMutation({
    mutationFn: (row: TestResultOut) =>
      httpClient.post(`/projects/${projectId}/defects`, {
        title: `【用例失败】${row.case_title}`.slice(0, 200),
        actual_result: row.actual_result || row.error_message,
        linked_case_id: row.case_id ?? undefined,
        linked_run_id: row.run_id,
        linked_result_id: row.id,
      }).then((r) => r.data as { defect_key: string }),
    onSuccess: (d) => message.success(`已创建缺陷 ${d.defect_key}`),
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const isCaseRun = run?.run_type === 'case_run';
  const open = !run?.finished_at;
  const rows = resultsQuery.data ?? [];
  const pendingManual = rows.filter((r) => r.metrics_json?.mode === 'manual' && r.status === 'unexecuted').length;
  const nonRunnable = rows.filter((r) => ['dedicated', 'evidence'].includes(String(r.metrics_json?.mode ?? ''))).length;
  const incompleteTotal = pendingManual + nonRunnable;

  return (
    <Drawer
      title={run?.name ?? '运行详情'}
      width="min(980px, 100vw)"
      open={Boolean(runId)}
      onClose={onClose}
      destroyOnHidden
      extra={(
        <Space>
          {isCaseRun && open ? (
            <Popconfirm
              title={
                incompleteTotal
                  ? `存在 ${incompleteTotal} 条未完成目标（待登记手工 ${pendingManual} 条、专业/仅证据 ${nonRunnable} 条），完成后将记为 incomplete，不会判为通过，确认结束？`
                  : '确认完成本次运行并锁定所有结果？'
              }
              onConfirm={() => complete.mutate()}
            >
              <Button type="primary" loading={complete.isPending} disabled={complete.isPending}>完成运行</Button>
            </Popconfirm>
          ) : null}
          {run?.finished_at && (run.failed_count > 0 || run.blocked_count > 0) ? (
            <Dropdown
              menu={{
                items: [
                  { key: 'original_manifest', label: '按原不可变清单重跑失败（复现原版本快照）' },
                  { key: 'current_version', label: '按当前最新版本重跑失败（同步最新用例/绑定）' },
                ],
                onClick: ({ key }) => rerun.mutate(key as 'original_manifest' | 'current_version'),
              }}
            >
              <Button loading={rerun.isPending}>重跑失败用例</Button>
            </Dropdown>
          ) : null}
        </Space>
      )}
    >
      {runQuery.isError ? <ErrorState error={runQuery.error} onRetry={runQuery.refetch} /> : null}
      {run ? (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          {run.plan_id ? <Alert type="info" showIcon message={`历史测试计划 #${run.plan_id} 产生的运行（只读）`} /> : null}
          {run.summary_json?.rerun_mode ? (
            <Alert
              type="info"
              showIcon
              message={`失败重跑模式：${run.summary_json.rerun_mode === 'original_manifest' ? '原不可变清单快照' : '当前最新版本'}（源运行 #${String(run.summary_json.source_run_id ?? '')}）`}
              action={
                run.summary_json.source_run_id && onRunChange ? (
                  <Button size="small" type="link" onClick={() => onRunChange(Number(run.summary_json?.source_run_id))}>
                    查看源运行
                  </Button>
                ) : null
              }
            />
          ) : null}
          {run.status === 'incomplete' ? <Alert type="warning" showIcon message="存在未执行或未登记目标，本次运行为 incomplete，绝不计为通过" /> : null}
          {run.finished_at ? (
            <Alert
              type="info"
              showIcon
              message={`该运行已于 ${formatDateTime(run.finished_at)} 锁定完结（版本 v${run.version ?? 1}${run.amended_at ? `，最近修订于 ${formatDateTime(run.amended_at)}` : ''}）${run.current_report_id ? ` · 当前报告 #${run.current_report_id}` : ''}。`}
            />
          ) : null}
          <Descriptions size="small" column={3} bordered>
            <Descriptions.Item label="业务结论"><StatusTag value={run.status} /></Descriptions.Item>
            <Descriptions.Item label="通过 / 总数">{`${run.passed_count} / ${run.total_count}`}</Descriptions.Item>
            <Descriptions.Item label="失败 / 阻塞 / 未执行">{`${run.failed_count} / ${run.blocked_count} / ${run.unexecuted_count}`}</Descriptions.Item>
            <Descriptions.Item label="开始">{formatDateTime(run.started_at)}</Descriptions.Item>
            <Descriptions.Item label="结束">{run.finished_at ? formatDateTime(run.finished_at) : '进行中'}</Descriptions.Item>
            <Descriptions.Item label="环境">{run.environment_id ? `#${run.environment_id}` : '未指定'}</Descriptions.Item>
          </Descriptions>
          <Table<TestResultOut>
            rowKey="id"
            size="small"
            loading={resultsQuery.isFetching}
            dataSource={rows}
            pagination={{ pageSize: 50 }}
            scroll={{ x: 860 }}
            locale={{ emptyText: run.job_id && open ? '自动执行中…' : '暂无结果' }}
            columns={[
              {
                title: '用例 / 版本',
                render: (_, r) => (
                  <Space direction="vertical" size={0}>
                    <Typography.Text>{r.case_title}</Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {String(r.metrics_json?.case_key ?? '')}
                      {r.metrics_json?.case_version ? ` · v${String(r.metrics_json.case_version)}` : ''}
                      {r.attempt_no > 1 || !r.is_final ? ` · 第 ${r.attempt_no} 次尝试${r.is_final ? '（最终）' : '（历史）'}` : ''}
                      {r.executed_by ? ` · 执行人 #${r.executed_by}` : ''}
                    </Typography.Text>
                  </Space>
                ),
              },
              {
                title: '方式',
                width: 115,
                render: (_, r) => {
                  const m = MODE_LABELS[String(r.metrics_json?.mode ?? '')];
                  return (
                    <Space size={4} wrap>
                      {m ? <Tag color={m.color}>{m.label}</Tag> : <Tag>—</Tag>}
                      {r.metrics_json?.is_draft ? <Tag color="gold">草稿</Tag> : null}
                    </Space>
                  );
                },
              },
              {
                title: '结果',
                width: 145,
                render: (_, r) => (
                  <Space size={4} wrap>
                    <StatusTag value={r.status} />
                    {r.metrics_json?.fenced_blocked ? <Tag color="error">围栏阻断（未发请求）</Tag> : null}
                    {r.metrics_json?.requires_reconciliation ? <Tag color="warning">外部结果未知待对账</Tag> : null}
                  </Space>
                ),
              },
              { title: '耗时', width: 80, render: (_, r) => formatDuration(r.duration_ms) },
              { title: '实际结果 / 说明', ellipsis: true, render: (_, r) => r.error_message || r.actual_result || '—' },
              {
                title: '操作',
                width: 155,
                render: (_, r) => (
                  <Space size={0}>
                    {isCaseRun && open && r.metrics_json?.mode === 'manual' ? (
                      <Button type="link" size="small" onClick={() => setRecording(r)}>
                        {r.status === 'unexecuted' ? '登记结果' : '修改'}
                      </Button>
                    ) : null}
                    {['failed', 'error', 'blocked'].includes(r.status) ? (
                      <Button type="link" size="small" loading={defect.isPending} onClick={() => defect.mutate(r)}>创建缺陷</Button>
                    ) : null}
                  </Space>
                ),
              },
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
