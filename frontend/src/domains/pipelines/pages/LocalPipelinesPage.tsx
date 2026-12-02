/**
 * 原生本地流水线管理工作台（Execution Center / Local Pipelines）：
 * 涵盖概览、编排与代码源、定时调度、运行历史、Allure 报告与飞书卡片通知五大运维视图。
 * 不包含任何外部 CI、Jenkins、Dagu 或云效配置。
 */
import { FolderAddOutlined, FolderOpenOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Select, Space, Table, Tabs, Tag } from 'antd';
import { useEffect, useState } from 'react';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { JobLogDrawer } from '@/domains/pipelines/components/JobLogDrawer';
import {
  PipelineCreateModal,
  type PipelineModalMode,
} from '@/domains/pipelines/components/PipelineCreateModal';
import { PipelineDagEditor } from '@/domains/pipelines/components/PipelineDagEditor';
import { PipelineDeliveryTab } from '@/domains/pipelines/components/PipelineDeliveryTab';
import { PipelineOverviewTab } from '@/domains/pipelines/components/PipelineOverviewTab';
import { PipelineRunsTable } from '@/domains/pipelines/components/PipelineRunsTable';
import { PipelineScheduleTab } from '@/domains/pipelines/components/PipelineScheduleTab';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function LocalPipelinesPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [modalMode, setModalMode] = useState<PipelineModalMode>(null);
  const [yamlConfig, setYamlConfig] = useState('');
  const [selectedPipelineId, setSelectedPipelineId] = useState<number | undefined>();
  const [runId, setRunId] = useState<number>();

  const localProjectsQuery = useQuery({
    queryKey: ['local-projects', projectId ?? 0],
    queryFn: () => pipelinesApi.listLocalProjects(projectId!),
    enabled: Boolean(projectId),
  });
  const workspacesQuery = useQuery({
    queryKey: queryKeys.pipelines.repos(projectId ?? 0),
    queryFn: () => pipelinesApi.listWorkspaces(projectId!),
    enabled: Boolean(projectId),
  });
  const environmentsQuery = useQuery({
    queryKey: ['project-environments', projectId ?? 0],
    queryFn: () => pipelinesApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });
  const channelsQuery = useQuery({
    queryKey: ['notification-channels', projectId ?? 0],
    queryFn: () => pipelinesApi.listNotificationChannels(projectId!),
    enabled: Boolean(projectId),
  });
  const pipelinesQuery = useQuery({
    queryKey: queryKeys.pipelines.list(projectId ?? 0),
    queryFn: () => pipelinesApi.listPipelines(projectId!),
    enabled: Boolean(projectId),
  });
  const jobsQuery = useQuery({
    queryKey: queryKeys.pipelines.jobs(projectId ?? 0),
    queryFn: () => pipelinesApi.listRuns(projectId!),
    refetchInterval: (query) =>
      query.state.data?.some((run) => ['queued', 'running'].includes(run.status)) ? 2000 : false,
    enabled: Boolean(projectId),
  });

  useEffect(() => {
    const list = pipelinesQuery.data ?? [];
    if (!selectedPipelineId && list.length > 0) {
      setSelectedPipelineId(list[0].id);
    }
  }, [pipelinesQuery.data, selectedPipelineId]);

  const cancelJobMutation = useMutation({
    mutationFn: (jobId: number) => pipelinesApi.cancelJob(projectId!, jobId),
    onSuccess: () => {
      message.success('已请求取消任务');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.jobs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const rerunMutation = useMutation({
    mutationFn: (id: number) => pipelinesApi.rerun(projectId!, id),
    onSuccess: () => {
      message.success('已按原 Commit SHA 提交失败步骤重跑');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.jobs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;
  if (pipelinesQuery.isError) return <ErrorState error={pipelinesQuery.error} onRetry={pipelinesQuery.refetch} />;

  const pipelines = pipelinesQuery.data ?? [];
  const activePipeline = pipelines.find((p) => p.id === selectedPipelineId) ?? pipelines[0] ?? null;

  async function openRunAllure(targetRunId: number) {
    try {
      const share = await pipelinesApi.createRunShareLink(projectId!, targetRunId);
      const url = share.allure_report_url.startsWith('http')
        ? share.allure_report_url
        : `${window.location.origin}${share.allure_report_url}`;
      window.open(url, '_blank', 'noopener,noreferrer');
    } catch (e) {
      message.error(getErrorMessage(e));
    }
  }

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="本地流水线"
        subtitle="Codeup/本地仓库受控拉取、定时 CI 调度、DAG/YAML 编排、真实 Allure 2 在线报告与飞书卡片投递"
        extra={
          <Space wrap>
            <Select
              style={{ width: 220 }}
              placeholder="选择当前流水线"
              value={activePipeline?.id}
              onChange={setSelectedPipelineId}
              options={pipelines.map((p) => ({
                value: p.id,
                label: `${p.name}${p.published_version ? ` (v${p.published_version})` : ' (草稿)'}`,
              }))}
            />
            <Button icon={<FolderAddOutlined />} onClick={() => setModalMode('local_project')}>
              注册本地项目
            </Button>
            <Button icon={<FolderOpenOutlined />} onClick={() => setModalMode('workspace')}>
              登记远端仓库
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalMode('pipeline')}>
              新建流水线
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'overview',
              label: '概览',
              children: (
                <PipelineOverviewTab
                  projectId={projectId}
                  pipeline={activePipeline}
                  runs={jobsQuery.data ?? []}
                  environments={environmentsQuery.data ?? []}
                  onOpenRun={setRunId}
                />
              ),
            },
            {
              key: 'workflow',
              label: '编排与代码源',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={12}>
                  <PipelineDagEditor
                    projectId={projectId}
                    pipelines={pipelines}
                    yamlValue={yamlConfig}
                    onYamlChange={setYamlConfig}
                  />
                  <Card size="small" title={`远端 Git 仓库 (${workspacesQuery.data?.length ?? 0})`}>
                    <Table
                      size="small"
                      rowKey="id"
                      pagination={false}
                      loading={workspacesQuery.isFetching}
                      dataSource={workspacesQuery.data ?? []}
                      columns={[
                        { title: '仓库名称', dataIndex: 'name' },
                        { title: '地址', dataIndex: 'repo_url', ellipsis: true },
                        { title: '默认分支', dataIndex: 'default_branch', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                        {
                          title: '操作',
                          width: 100,
                          render: (_, r) => (
                            <Button
                              size="small"
                              type="link"
                              onClick={() =>
                                void pipelinesApi
                                  .syncWorkspaceBranches(projectId, r.id)
                                  .then(() => message.success('分支信息已同步'))
                                  .catch((e) => message.error(getErrorMessage(e)))
                              }
                            >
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
              children: (
                <PipelineScheduleTab
                  projectId={projectId}
                  pipeline={activePipeline}
                  environments={environmentsQuery.data ?? []}
                />
              ),
            },
            {
              key: 'runs',
              label: `运行历史 (${jobsQuery.data?.length ?? 0})`,
              children: jobsQuery.isError ? (
                <ErrorState error={jobsQuery.error} onRetry={jobsQuery.refetch} />
              ) : (
                <PipelineRunsTable
                  items={jobsQuery.data ?? []}
                  loading={jobsQuery.isFetching}
                  onInspect={setRunId}
                  onCancel={(jobId) => cancelJobMutation.mutate(jobId)}
                  onRerun={(id) => {
                    if (!rerunMutation.isPending) rerunMutation.mutate(id);
                  }}
                  onOpenAllure={(id) => void openRunAllure(id)}
                />
              ),
            },
            {
              key: 'delivery',
              label: 'Allure 与通知',
              children: (
                <PipelineDeliveryTab
                  projectId={projectId}
                  pipeline={activePipeline}
                  runs={jobsQuery.data ?? []}
                  channels={channelsQuery.data ?? []}
                />
              ),
            },
          ]}
        />
      </Card>

      <PipelineCreateModal
        projectId={projectId}
        mode={modalMode}
        yamlConfig={yamlConfig}
        workspaces={workspacesQuery.data ?? []}
        localProjects={localProjectsQuery.data ?? []}
        channels={channelsQuery.data ?? []}
        onClose={() => setModalMode(null)}
      />

      {runId && <JobLogDrawer projectId={projectId} runId={runId} onClose={() => setRunId(undefined)} />}
    </div>
  );
}
