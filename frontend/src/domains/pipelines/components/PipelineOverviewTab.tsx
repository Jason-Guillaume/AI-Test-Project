/**
 * 流水线概览标签页：展示 Runner 依赖预检状态、最近一次执行、下次定时计划、分支/环境绑定与手动触发入口。
 */
import { CheckCircleOutlined, ExclamationCircleOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Col, Descriptions, Input, Row, Select, Space, Switch, Tag, Typography } from 'antd';
import { useState } from 'react';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { PipelineOut, Schemas } from '@/shared/api/types';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, formatDuration } from '@/shared/lib/formatters';

interface PipelineOverviewTabProps {
  projectId: number;
  pipeline: PipelineOut | null;
  latest: import('@tanstack/react-query').UseQueryResult<Schemas['PaginatedResponse_PipelineRunOut_']>;
  environments: Schemas['EnvironmentOut'][];
  onOpenRun: (runId: number) => void;
}

export function PipelineOverviewTab({
  projectId,
  pipeline,
  latest,
  environments,
  onOpenRun,
}: PipelineOverviewTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [branchOverride, setBranchOverride] = useState('');
  const [shaOverride, setShaOverride] = useState('');
  const [envOverride, setEnvOverride] = useState<number | undefined>();

  const preflightQuery = useQuery({
    queryKey: ['runner-preflight', projectId],
    queryFn: () => pipelinesApi.getRunnerPreflight(projectId),
  });

  const triggerMutation = useMutation({
    mutationFn: () =>
      pipelinesApi.triggerPipeline(projectId, pipeline!.id, {
        branch: branchOverride.trim() || pipeline!.schedule_branch || '',
        environment_id: envOverride ?? pipeline!.schedule_environment_id ?? null,
        requested_commit_sha: shaOverride.trim(),
        params: {},
        trigger_source: 'manual',
        priority: 50,
        use_draft: false,
      }),
    onSuccess: (run) => {
      message.success(`已触发流水线运行 #${run.id}`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.jobs(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipeline-runs', pipeline?.id] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleScheduleMutation = useMutation({
    mutationFn: (enabled: boolean) =>
      pipelinesApi.savePipeline(projectId, pipeline!.id, { schedule_enabled: enabled }),
    onSuccess: () => {
      message.success('定时开关状态已更新');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!pipeline) {
    return <EmptyState description="请先在上方选择或新建一条流水线" />;
  }

  const lastRun = latest.data?.items?.[0];
  const envName = environments.find((e) => e.id === pipeline.schedule_environment_id)?.name ?? '默认环境';
  const preflight = preflightQuery.data;

  return (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={15}>
        <Card
          size="small"
          title="流水线运行状态"
          extra={
            <Space>
              <Typography.Text type="secondary">定时启用</Typography.Text>
              <Switch
                checked={pipeline.schedule_enabled}
                loading={toggleScheduleMutation.isPending}
                disabled={pipeline.status !== 'published' || !pipeline.schedule_cron || (!pipeline.repository_id && !pipeline.local_project_id)}
                onChange={(checked) => toggleScheduleMutation.mutate(checked)}
              />
            </Space>
          }
        >
          <Descriptions column={{ xs: 1, sm: 2 }} size="small" bordered>
            <Descriptions.Item label="流水线状态">
              <StatusTag value={pipeline.status} />
            </Descriptions.Item>
            <Descriptions.Item label="已发布版本">
              {pipeline.published_version ? `v${pipeline.published_version}` : '未发布'}
            </Descriptions.Item>
            <Descriptions.Item label="默认分支">{pipeline.schedule_branch || '跟随仓库默认'}</Descriptions.Item>
            <Descriptions.Item label="目标环境">{envName}</Descriptions.Item>
            <Descriptions.Item label="下次计划执行">
              {pipeline.next_scheduled_run_at ? formatDateTime(pipeline.next_scheduled_run_at) : '未启用或未发布'}
            </Descriptions.Item>
            <Descriptions.Item label="上次定时触发">
              {pipeline.schedule_last_triggered_at ? formatDateTime(pipeline.schedule_last_triggered_at) : '暂无'}
            </Descriptions.Item>
            {pipeline.schedule_last_skip_reason && (
              <Descriptions.Item label="最近跳过原因" span={2}>
                <Tag color="orange">{pipeline.schedule_last_skip_reason}</Tag>
              </Descriptions.Item>
            )}
          </Descriptions>

          <Card size="small" type="inner" title="立即手动执行" style={{ marginTop: 12 }}>
            <Space wrap style={{ width: '100%' }}>
              <Input
                style={{ width: 160 }}
                placeholder={`分支（默认 ${pipeline.schedule_branch || 'main'}）`}
                value={branchOverride}
                onChange={(e) => setBranchOverride(e.target.value)}
              />
              <Input
                style={{ width: 180 }}
                placeholder="可选固定 Commit SHA"
                value={shaOverride}
                onChange={(e) => setShaOverride(e.target.value)}
              />
              <Select
                allowClear
                style={{ width: 150 }}
                placeholder="选择环境"
                value={envOverride}
                onChange={setEnvOverride}
                options={environments.map((e) => ({ value: e.id, label: e.name }))}
              />
              <Button
                type="primary"
                icon={<PlayCircleOutlined />}
                disabled={pipeline.status !== 'published' || !pipeline.published_version || (!pipeline.repository_id && !pipeline.local_project_id)}
                loading={triggerMutation.isPending}
                onClick={() => triggerMutation.mutate()}
              >
                立即运行
              </Button>
            </Space>
          </Card>
        </Card>
      </Col>

      <Col xs={24} lg={9}>
        <Card size="small" title="Runner 环境预检">
          {preflightQuery.isError ? (
            <ErrorState error={preflightQuery.error} onRetry={preflightQuery.refetch} />
          ) : (
            <Space direction="vertical" style={{ width: '100%' }}>
              <Tag
                color={preflight?.ready ? 'success' : 'warning'}
                icon={preflight?.ready ? <CheckCircleOutlined /> : <ExclamationCircleOutlined />}
              >
                {preflightQuery.isPending ? '正在检查 Runner 环境…' : preflight?.ready ? 'Runner 依赖就绪' : `缺失依赖：${(preflight?.missing ?? []).join(', ') || '检查中'}`}
              </Tag>
              <Space wrap size={[4, 4]}>
                {(preflight?.checks ?? []).map((chk) => (
                  <Tag key={String(chk.name)} color={chk.ok ? 'blue' : 'red'}>
                    {String(chk.name)}: {chk.ok ? 'OK' : '缺失'}
                  </Tag>
                ))}
              </Space>
            </Space>
          )}
        </Card>

        <Card size="small" title="最近一次运行" style={{ marginTop: 12 }}>
          {latest.isError ? <ErrorState error={latest.error} onRetry={latest.refetch} /> : latest.isPending ? '正在加载最近运行…' : lastRun ? (
            <Space direction="vertical" style={{ width: '100%' }} size={6}>
              <Space>
                <Typography.Text strong>Run #{lastRun.id}</Typography.Text>
                <StatusTag value={lastRun.status} />
                {lastRun.allure_report_status && <Tag color="geekblue">Allure: {lastRun.allure_report_status}</Tag>}
              </Space>
              <Typography.Text type="secondary">
                分支：{lastRun.branch} @ {(lastRun.resolved_commit_sha || 'local').slice(0, 8)} · 耗时：{formatDuration(lastRun.duration_ms)}
              </Typography.Text>
              {lastRun.error_message && <Typography.Text type="danger">{lastRun.error_message}</Typography.Text>}
              <Button size="small" type="link" style={{ paddingLeft: 0 }} onClick={() => onOpenRun(lastRun.id)}>
                查看步骤与日志
              </Button>
            </Space>
          ) : (
            <Typography.Text type="secondary">该流水线暂无运行记录</Typography.Text>
          )}
        </Card>
      </Col>
    </Row>
  );
}
