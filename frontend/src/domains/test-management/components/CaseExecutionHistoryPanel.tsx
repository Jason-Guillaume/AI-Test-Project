/**
 * 用例执行历史：展示多来源不可变证据、覆盖角色、必选/替代策略、版本、环境与聚合验证裁决原因。
 */
import { useQuery } from '@tanstack/react-query';
import { Alert, Select, Space, Table, Tag, Tooltip, Typography } from 'antd';
import { useState } from 'react';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { DERIVED_STATUS_LABELS, executionApi, type CaseHistoryResult } from '@/domains/test-management/api/executionApi';
import { queryKeys } from '@/shared/api/queryKeys';
import { ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

const RUN_TYPE_LABEL: Record<string, string> = {
  case_run: '用例运行',
  ci_import: '结果导入',
  ci: '流水线',
  local_pipeline: '流水线',
  api: '接口执行',
  web: 'Web UI',
  security: '安全扫描',
  plan: '历史计划',
};

const ROLE_TAG: Record<string, { label: string; color: string }> = {
  full: { label: '完整覆盖', color: 'blue' },
  partial: { label: '部分覆盖', color: 'gold' },
  unknown: { label: '未知角色', color: 'default' },
};

export function CaseExecutionHistoryPanel({
  projectId,
  caseId,
  onOpenRun,
}: {
  projectId: number;
  caseId: number;
  onOpenRun?: (runId: number) => void;
}) {
  const [environmentId, setEnvironmentId] = useState<number | undefined>();
  const envs = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => projectsApi.listEnvironments(projectId),
  });
  const history = useQuery({
    queryKey: ['project', projectId, 'case-history', caseId, environmentId ?? 'all'],
    queryFn: () => executionApi.caseHistory(projectId, caseId, environmentId),
  });
  if (history.isError) return <ErrorState error={history.error} onRetry={history.refetch} />;
  const data = history.data;
  const derived = DERIVED_STATUS_LABELS[data?.derived_status ?? 'no_evidence'];

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space wrap>
          <Typography.Text>当前版本验证状态：</Typography.Text>
          <Tooltip title={data?.verdict_reason || data?.coverage_policy}>
            <Tag color={derived?.color}>{derived?.label ?? data?.derived_status}</Tag>
          </Tooltip>
          {data?.has_contradiction ? <Tag color="error">存在矛盾证据</Tag> : null}
          {data?.needs_review ? <Tag color="orange">需人工复核</Tag> : null}
          {data ? <Tag>当前 v{data.case_version}</Tag> : null}
        </Space>
        <Select
          allowClear
          size="small"
          style={{ width: 170 }}
          placeholder="按环境筛选证据"
          value={environmentId}
          onChange={setEnvironmentId}
          options={(envs.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
        />
      </Space>
      {data?.environment_verdicts && data.environment_verdicts.length > 0 ? (
        <Space wrap size={6}>
          <Typography.Text type="secondary">分环境独立裁决：</Typography.Text>
          {data.environment_verdicts.map((ev) => {
            const meta = DERIVED_STATUS_LABELS[ev.status];
            return (
              <Tooltip key={ev.environment_key} title={ev.reason}>
                <Tag color={meta?.color}>
                  {ev.environment_name}：{meta?.label ?? ev.status}（{ev.evidence_count}）
                </Tag>
              </Tooltip>
            );
          })}
        </Space>
      ) : null}
      {data?.verdict_reason ? (
        <Alert
          type={data.has_contradiction ? 'error' : data.needs_review ? 'warning' : 'info'}
          showIcon
          message={data.verdict_reason}
          description={data.coverage_policy}
        />
      ) : null}
      <Table<CaseHistoryResult>
        rowKey="result_id"
        size="small"
        loading={history.isFetching}
        dataSource={data?.results}
        scroll={{ x: 860 }}
        pagination={{ pageSize: 10 }}
        locale={{ emptyText: '暂无执行记录' }}
        columns={[
          {
            title: '运行',
            render: (_, r) =>
              onOpenRun ? (
                <button type="button" className="atp-text-button" onClick={() => onOpenRun(r.run_id)}>
                  {r.run_name}
                </button>
              ) : (
                r.run_name
              ),
          },
          {
            title: '证据来源 / 策略',
            width: 200,
            render: (_, r) => {
              const role = ROLE_TAG[r.coverage_role ?? 'unknown'] ?? ROLE_TAG.unknown;
              return (
                <Space size={4} wrap>
                  <Tag>{RUN_TYPE_LABEL[r.run_type] ?? r.run_type}</Tag>
                  <Tag color={role.color}>{role.label}</Tag>
                  {r.is_required ? <Tag color="purple">必选</Tag> : <Tag>替代/可选</Tag>}
                </Space>
              );
            },
          },
          {
            title: '结果',
            width: 140,
            render: (_, r) => (
              <Space size={4} wrap>
                <StatusTag value={r.status} />
                {!r.is_final ? <Tag>重试 #{r.attempt_no}</Tag> : null}
                {r.is_stale ? <Tag color="orange">过时版本</Tag> : null}
                {r.historical_unverified ? <Tag>历史未验证</Tag> : null}
                {r.reconciliation_conflict ? <Tag color="error">对账冲突</Tag> : null}
              </Space>
            ),
          },
          {
            title: '版本 / 环境',
            width: 120,
            render: (_, r) => (
              <Space direction="vertical" size={0}>
                <span>{r.case_version ? `v${r.case_version}` : '—'}{r.asset_revision ? ` · r${r.asset_revision}` : ''}</span>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {r.environment_name || (r.environment_id ? `环境 #${r.environment_id}` : '未指定环境')}
                </Typography.Text>
              </Space>
            ),
          },
          { title: '耗时', width: 75, render: (_, r) => formatDuration(r.duration_ms) },
          { title: '时间', width: 150, render: (_, r) => formatDateTime(r.created_at) },
          { title: '说明', ellipsis: true, dataIndex: 'error_message' },
        ]}
      />
    </Space>
  );
}
