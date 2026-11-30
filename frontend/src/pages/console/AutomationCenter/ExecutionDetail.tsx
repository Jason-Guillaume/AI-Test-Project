// 自动化记录详情，保存并展示本地执行证据，同时保留流水线状态操作、日志与 Allure 链接。
import { Alert, App, Button, Descriptions, Drawer, Space, Typography } from 'antd';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationExecution } from '@/features/automation/contracts';
import { getErrorMessage } from '@/shared/api/client';
import { LoadingState } from '@/shared/ui/PageState';
import { CommitTraceSummary, ReportLink, StatusTag, providerLabel } from './shared';

/** 打开单条记录，并按执行来源提供日志、版本追溯和已有远端操作。 */
export function AutomationExecutionDetail({ runId, projectId, detail, onClose }: {
  runId: number | null;
  projectId?: number;
  detail: UseQueryResult<AutomationExecution>;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [params, setParams] = useSearchParams();
  const [logRunId, setLogRunId] = useState<number | null>(null);
  const queryClient = useQueryClient();
  const mismatchedProject = projectId != null && detail.data != null && detail.data.project_id !== projectId;
  const row = mismatchedProject ? undefined : detail.data;
  const local = row?.local_execution;
  const active = row?.status === 'RUNNING' || row?.status === 'PENDING';
  const showLog = runId != null && (local != null || logRunId === runId);
  const logQuery = useQuery({
    // 本地记录进入终态后重新读取日志，避免停轮询时保留空结果。
    queryKey: ['automation-console-log', runId, local ? active : undefined],
    queryFn: () => automationApi.consoleLog(runId!),
    enabled: showLog && row != null,
    retry: false,
    refetchInterval: active ? 5000 : false,
  });

  const update = useMutation({
    mutationFn: ({ action, execution }: { action: 'sync' | 'cancel' | 'retry'; execution: AutomationExecution }) => {
      if (action === 'sync') return automationApi.sync(execution.id);
      if (action === 'cancel') return automationApi.cancel(execution.id);
      return automationApi.trigger(execution.automation_project_id, {
        pipeline_id: execution.pipeline_id, branch: execution.branch,
        environment_name: execution.environment_name, pytest_args: execution.pytest_args,
        test_tags: execution.test_tags, test_scope: execution.test_scope, idempotency_key: crypto.randomUUID(),
      });
    },
    onSuccess: (result, { action }) => {
      queryClient.setQueryData(['automation-execution', result.id], result);
      void queryClient.invalidateQueries({ queryKey: ['automation-executions', result.project_id] });
      if (action === 'retry') {
        const next = new URLSearchParams(params);
        next.delete('executionId');
        next.set('runId', String(result.id));
        setParams(next);
      }
    },
    onError: (error) => message.error(getErrorMessage(error, '流水线操作失败')),
  });

  return <Drawer title={`自动化执行 #${runId ?? ''}`} open={runId != null} onClose={onClose} width="min(760px, 100vw)" destroyOnHidden>
    {detail.isLoading && <LoadingState />}
    {detail.isError && <Alert type="error" message={getErrorMessage(detail.error, '读取执行记录失败')}
      action={<Button onClick={() => void detail.refetch()}>重试</Button>} />}
    {mismatchedProject && <Alert type="error" message="该记录不属于链接指定的项目" />}
    {row && <>
      <Descriptions size="small" bordered column={1}>
        <Descriptions.Item label="状态"><StatusTag status={row.status} /></Descriptions.Item>
        <Descriptions.Item label="自动化项目">{row.automation_project_name || `#${row.automation_project_id}`}</Descriptions.Item>
        <Descriptions.Item label="执行方式">{row.integration_config_name || providerLabel(row.provider_type)}</Descriptions.Item>
        <Descriptions.Item label="执行配置">{row.pipeline_id || '—'}</Descriptions.Item>
        <Descriptions.Item label="分支">{row.branch || (local ? '分离 HEAD' : '—')}</Descriptions.Item>
        <Descriptions.Item label="实际检出提交">
          <CommitTraceSummary expectedSha={row.expected_commit_sha} actualSha={row.actual_commit_sha} legacyCommit={row.git_commit}
            matchStatus={row.commit_match_status} warning={row.checkout_warning} executionStatus={row.status} />
        </Descriptions.Item>
        <Descriptions.Item label="测试环境">{row.environment_name || '—'}</Descriptions.Item>
        {local && <>
          <Descriptions.Item label="测试脚本">{local.script}</Descriptions.Item>
          <Descriptions.Item label="脚本 SHA-256"><Typography.Text copyable>{local.script_sha256}</Typography.Text></Descriptions.Item>
          <Descriptions.Item label="退出码">{local.exit_code ?? '—'}</Descriptions.Item>
          <Descriptions.Item label="工作区">
            <Space direction="vertical">
              <Typography.Text>{local.worktree_dirty ? '有未提交改动' : '干净'}</Typography.Text>
              {local.worktree_dirty && <Typography.Text copyable>状态摘要 {local.worktree_status_sha256}</Typography.Text>}
              {local.worktree_status_truncated && <Typography.Text type="secondary">仅展示部分状态条目</Typography.Text>}
              {local.worktree_status.length > 0 && <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{local.worktree_status.join('\n')}</pre>}
            </Space>
          </Descriptions.Item>
        </>}
        {!local && <>
          <Descriptions.Item label="队列 / 构建号">{row.external_queue_id || '—'} / {row.external_build_number || row.pipeline_run_id || '—'}</Descriptions.Item>
          {row.external_run_url && <Descriptions.Item label="远端构建">
            <a href={row.external_run_url} target="_blank" rel="noreferrer">打开远端构建</a>
          </Descriptions.Item>}
          <Descriptions.Item label="外部状态">{row.external_status || '—'}</Descriptions.Item>
          <Descriptions.Item label="通知">{row.notify_status}</Descriptions.Item>
          <Descriptions.Item label="报告"><ReportLink reportId={row.report_id} /></Descriptions.Item>
        </>}
      </Descriptions>
      {row.error_message && <Alert style={{ marginTop: 12 }} type={row.status === 'UNVERIFIED' ? 'warning' : 'error'} message={row.error_message} />}
      <Space style={{ marginTop: 12 }} wrap>
        {!local && <Button onClick={() => setLogRunId(row.id)}>构建日志</Button>}
        {row.provider_type === 'MCP' && active && !row.sync_stopped && <>
          <Button loading={update.isPending} onClick={() => update.mutate({ action: 'sync', execution: row })}>同步状态</Button>
          <Button loading={update.isPending} onClick={() => update.mutate({ action: 'cancel', execution: row })}>取消构建</Button>
        </>}
        {row.provider_type === 'MCP' && ['FAILED', 'TIMEOUT', 'CANCELLED'].includes(row.status)
          && <Button loading={update.isPending} onClick={() => update.mutate({ action: 'retry', execution: row })}>重新触发</Button>}
      </Space>
      {showLog && <>
        <Typography.Title level={5}>执行日志</Typography.Title>
        {logQuery.data?.truncated && <Typography.Text type="secondary">仅显示日志末尾 200 KB</Typography.Text>}
        {logQuery.isError
          ? <Alert type="error" message={getErrorMessage(logQuery.error, '读取日志失败')}
              action={<Button onClick={() => void logQuery.refetch()}>重试</Button>} />
          : <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: '50vh', overflow: 'auto' }}>
              {logQuery.isPending ? '正在读取日志…' : logQuery.data?.content || '暂无日志'}
            </pre>}
      </>}
    </>}
  </Drawer>;
}
