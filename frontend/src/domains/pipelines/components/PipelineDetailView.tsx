import { usePipelineNavigation } from '../hooks/usePipelineNavigation';
import { PipelineSource } from './PipelineSource';
/**
 * 单流水线详情视图：由 URL 中的唯一 pipelineId 驱动概览、编排与代码源、定时调度、运行历史与 Allure 投递。
 * 所有子查询均严格按 pipelineId 过滤，绝不混入项目内其他流水线记录。
 */
import { ArrowLeftOutlined, CopyOutlined, UndoOutlined } from '@ant-design/icons';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { PipelineDagEditor } from '@/domains/pipelines/components/PipelineDagEditor';
import { PipelineDeliveryTab } from '@/domains/pipelines/components/PipelineDeliveryTab';
import { PipelineOverviewTab } from '@/domains/pipelines/components/PipelineOverviewTab';
import { PipelineRunsTable } from '@/domains/pipelines/components/PipelineRunsTable';
import { PipelineScheduleTab } from '@/domains/pipelines/components/PipelineScheduleTab';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { GitRepoOut, PipelineOut, Schemas } from '@/shared/api/types';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

interface PipelineDetailViewProps {
  projectId: number;
  pipelineId: number;
  pipeline: PipelineOut | null;
  latest: import('@tanstack/react-query').UseQueryResult<Schemas['PaginatedResponse_PipelineRunOut_']>;
  initialTab?: string;
  workspaces: GitRepoOut[];
  environments: Schemas['EnvironmentOut'][];
  channels: Schemas['NotificationChannelOut'][];
  onBack: () => void;
  onSelectPipeline: (id: number) => void;
  onOpenRun: (runId: number) => void;
}

export function PipelineDetailView({
  projectId, pipelineId, pipeline, latest, initialTab, workspaces, environments, channels,
  onBack, onSelectPipeline, onOpenRun,
}: PipelineDetailViewProps) {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const activeTab = initialTab || 'overview';
  const [editorDirty, setEditorDirty] = useState(false);
  const { params, change } = usePipelineNavigation(editorDirty);
  const runsPage = Math.max(1, parseInt(params.get('runPage') || '1', 10) || 1);
  const runsPageSize = Math.min(100, Math.max(1, parseInt(params.get('runSize') || '20', 10) || 20));
  const runStatusFilter = params.get('runStatus') || undefined;
  const runKeyword = params.get('runQuery') || '';

  const runsQuery = useQuery({
    queryKey: ['project', projectId, 'pipeline-runs', pipelineId, runsPage, runsPageSize, runStatusFilter, runKeyword],
    queryFn: () =>
      pipelinesApi.listRunsPaged(projectId, {
        pipeline_id: pipelineId,
        page: runsPage,
        page_size: runsPageSize,
        status: runStatusFilter,
        keyword: runKeyword.trim() || undefined,
      }),
    placeholderData: keepPreviousData,
    staleTime: 0,
    refetchInterval: (q) => (q.state.data?.items?.some((r) => ['queued', 'running'].includes(r.status)) ? 2000 : false),
    enabled: Boolean(projectId && pipelineId && activeTab === 'runs'),
  });
  const runsItems = runsQuery.data?.items ?? [];
  const runsTotal = runsQuery.data?.total ?? 0;

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipeline-runs', pipelineId] });
  };

  const cancelJob = useMutation({
    mutationFn: (jobId: number) => pipelinesApi.cancelJob(projectId, jobId),
    onSuccess: () => { message.success('已请求取消任务'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const rerun = useMutation({
    mutationFn: (id: number) => pipelinesApi.rerun(projectId, id),
    onSuccess: () => { message.success('已按原 Commit SHA 提交失败步骤重跑'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const duplicate = useMutation({
    mutationFn: () => pipelinesApi.duplicatePipeline(projectId, pipelineId),
    onSuccess: (copy) => { message.success(`已复制为禁用草稿「${copy.name}」`); invalidate(); onSelectPipeline(copy.id); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const archive = useMutation({
    mutationFn: () => pipelinesApi.archivePipeline(projectId, pipelineId, false),
    onSuccess: () => { message.success('流水线已归档'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const restore = useMutation({
    mutationFn: () => pipelinesApi.restorePipeline(projectId, pipelineId),
    onSuccess: () => { message.success('流水线已恢复（定时保持关闭）'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  async function openRunAllure(targetRunId: number) {
    try {
      const share = await pipelinesApi.createRunShareLink(projectId, targetRunId);
      const url = share.allure_report_url.startsWith('http') ? share.allure_report_url : `${window.location.origin}${share.allure_report_url}`;
      window.open(url, '_blank', 'noopener,noreferrer');
    } catch (e) {
      message.error(getErrorMessage(e));
    }
  }

  if (!pipeline) {
    return (
      <Card size="small">
        <EmptyState description={`未找到流水线 #${pipelineId}（可能已删除或不属于当前项目）`} action={<Button onClick={onBack}>返回流水线清单</Button>} />
      </Card>
    );
  }

  const archived = pipeline.status === 'archived';
  const repo = pipeline.repository_id ? workspaces.find((w) => w.id === pipeline.repository_id) : undefined;

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Card size="small">
        <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
          <Space wrap>
            <Button icon={<ArrowLeftOutlined />} onClick={onBack}>返回清单</Button>
            <Typography.Title level={5} style={{ margin: 0 }}>{pipeline.name}</Typography.Title>
            <StatusTag value={pipeline.status} />
            <Tag>当前 v{pipeline.current_version}</Tag>
            <Tag color={pipeline.published_version ? 'blue' : 'default'}>
              {pipeline.published_version ? `已发布 v${pipeline.published_version}` : '未发布'}
            </Tag>
            <Tag>{repo ? `${repo.name} · ${pipeline.schedule_branch || repo.default_branch}` : (pipeline.schedule_branch || '本地分支')}</Tag>
          </Space>
          <Space wrap>
            <Button icon={<CopyOutlined />} disabled={editorDirty} loading={duplicate.isPending} onClick={() => duplicate.mutate()}>复制为禁用草稿</Button>
            {archived ? (
              <Button type="primary" icon={<UndoOutlined />} loading={restore.isPending} onClick={() => restore.mutate()}>恢复流水线</Button>
            ) : (
              <Button
                danger
                disabled={editorDirty} loading={archive.isPending}
                onClick={() => {
                  modal.confirm({
                    title: `确认归档流水线「${pipeline.name}」？`,
                    content: '归档后将立即停止定时调度且拒绝新的触发；历史运行记录、版本与 Allure 报告将保留只读，后续可随时恢复。',
                    okText: '确认归档',
                    okButtonProps: { danger: true },
                    cancelText: '取消',
                    onOk: () => archive.mutateAsync(),
                  });
                }}
              >
                归档流水线
              </Button>
            )}
          </Space>
        </Space>
      </Card>
      {!pipeline.repository_id && !pipeline.local_project_id && !archived && (
        <Alert type="warning" showIcon message="尚未绑定代码源，无法发布或运行"
          action={<Button onClick={() => change({ tab: 'workflow' })}>绑定代码源</Button>} />
      )}
      {archived ? <Alert type="warning" showIcon message="当前流水线已归档：定时调度已关闭且拒绝新触发；历史运行、版本与 Allure 报告保留只读。" /> : null}
      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={tab => change({ tab })}
          items={[
            {
              key: 'overview',
              label: '概览',
              children: <PipelineOverviewTab latest={latest} projectId={projectId} pipeline={pipeline} environments={environments} onOpenRun={onOpenRun} />,
            },
            {
              key: 'workflow',
              label: '编排与代码源',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={12}>
                  <PipelineSource projectId={projectId} pipeline={pipeline} workspaces={workspaces} />
                  <PipelineDagEditor key={`${pipeline.id}-${pipeline.current_version}-${pipeline.status}`} projectId={projectId} pipeline={pipeline} onDirtyChange={setEditorDirty} />
                  <Card size="small" title={`远端 Git 仓库 (${workspaces.length})`}>
                    <Table
                      size="small" rowKey="id" pagination={false} dataSource={workspaces}
                      columns={[
                        { title: '仓库名称', dataIndex: 'name' },
                        { title: '地址', dataIndex: 'repo_url', ellipsis: true },
                        { title: '默认分支', dataIndex: 'default_branch', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                        {
                          title: '操作', width: 100,
                          render: (_, r) => (
                            <Button size="small" type="link" onClick={() => void pipelinesApi.syncWorkspaceBranches(projectId, r.id).then(() => message.success('分支信息已同步')).catch((e) => message.error(getErrorMessage(e)))}>
                              同步分支
                            </Button>
                          ),
                        },
                      ]}
                    />
                  </Card>
                </Space>
              ),
            },
            {
              key: 'schedule',
              label: '定时调度',
              children: <PipelineScheduleTab projectId={projectId} pipeline={pipeline} environments={environments} />,
            },
            {
              key: 'runs',
              label: runsQuery.data ? `运行历史 (${runsTotal})` : '运行历史',
              children: runsQuery.isError ? <ErrorState error={runsQuery.error} onRetry={runsQuery.refetch} /> : (
                <PipelineRunsTable
                  items={runsItems} loading={runsQuery.isFetching}
                  page={runsPage} pageSize={runsPageSize} total={runsTotal}
                  statusFilter={runStatusFilter} keyword={runKeyword}
                  onPageChange={(p, ps) => change({ runPage: ps === runsPageSize ? p : 1, runSize: ps })}
                  onStatusFilterChange={runStatus => change({ runStatus, runPage: 1 })}
                  onKeywordChange={runQuery => change({ runQuery, runPage: 1 })}
                  onReset={() => change({ runQuery: '', runStatus: undefined, runPage: 1 })}
                  onInspect={onOpenRun}
                  onCancel={(jobId) => cancelJob.mutate(jobId)} onRerun={(id) => { if (!rerun.isPending) rerun.mutate(id); }}
                  onOpenAllure={(id) => void openRunAllure(id)}
                />
              ),
            },
            {
              key: 'delivery',
              label: 'Allure 与通知',
              children: <PipelineDeliveryTab projectId={projectId} pipeline={pipeline} runs={runsItems} channels={channels} />,
            },
          ]}
        />
      </Card>
    </Space>
  );
}
