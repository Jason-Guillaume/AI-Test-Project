/**
 * 原生本地流水线管理页面：
 * 涵盖本地项目工作区、流水线列表与 DAG/YAML 编排、参数触发、运行历史、只读日志查看、任务取消/重跑、制品与 Allure 报告入口。
 * 不包含任何外部 CI、Jenkins、Dagu 或云效配置。
 */
import { DownloadOutlined, FolderOpenOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { JobLogDrawer } from '@/domains/pipelines/components/JobLogDrawer';
import {
  PipelineCreateModal,
  type PipelineModalMode,
} from '@/domains/pipelines/components/PipelineCreateModal';
import { PipelineDagEditor } from '@/domains/pipelines/components/PipelineDagEditor';
import { PipelineRunsTable } from '@/domains/pipelines/components/PipelineRunsTable';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ExecutionJobOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { formatBytes, formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function LocalPipelinesPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [modalMode, setModalMode] = useState<PipelineModalMode>(null);
  const [yamlConfig, setYamlConfig] = useState('');
  const [logJob, setLogJob] = useState<ExecutionJobOut | null>(null);

  const workspacesQuery = useQuery({
    queryKey: queryKeys.pipelines.repos(projectId ?? 0),
    queryFn: () => pipelinesApi.listWorkspaces(projectId!),
    enabled: Boolean(projectId),
  });
  const pipelinesQuery = useQuery({
    queryKey: queryKeys.pipelines.list(projectId ?? 0),
    queryFn: () => pipelinesApi.listPipelines(projectId!),
    enabled: Boolean(projectId),
  });
  const jobsQuery = useQuery({
    queryKey: queryKeys.pipelines.jobs(projectId ?? 0),
    queryFn: () => pipelinesApi.listJobs(projectId!, { page: 1, page_size: 50 }),
    enabled: Boolean(projectId),
  });
  const artifactsQuery = useQuery({
    queryKey: queryKeys.pipelines.artifacts(projectId ?? 0),
    queryFn: () => pipelinesApi.listArtifacts(projectId!),
    enabled: Boolean(projectId),
  });

  const triggerMutation = useMutation({
    mutationFn: (pipelineId: number) =>
      pipelinesApi.triggerPipeline(projectId!, pipelineId, {
        branch: 'main',
        params: {},
        trigger_source: 'manual',
        priority: 50,
        use_draft: false,
      }),
    onSuccess: () => {
      message.success('流水线已触发运行');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.jobs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const cancelJobMutation = useMutation({
    mutationFn: (jobId: number) => pipelinesApi.cancelJob(projectId!, jobId),
    onSuccess: () => {
      message.success('已请求取消任务');
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.jobs(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="本地流水线"
        subtitle="原生本地工作区、React Flow DAG 可视化编排、Monaco YAML 配置、只读运行日志与 Allure 制品归档"
        extra={
          <Space>
            <Button icon={<FolderOpenOutlined />} onClick={() => setModalMode('workspace')}>
              绑定工作区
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
              key: 'pipelines',
              label: `流水线列表 (${pipelinesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={pipelinesQuery.isFetching}
                  dataSource={pipelinesQuery.data ?? []}
                  columns={[
                    { title: '流水线名称', dataIndex: 'name' },
                    { title: '执行引擎', width: 120, render: () => <Tag color="blue">本地原生执行器</Tag> },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 140,
                      render: (_, r) => (
                        <Button
                          size="small"
                          type="primary"
                          ghost
                          icon={<PlayCircleOutlined />}
                          loading={triggerMutation.isPending}
                          onClick={() => triggerMutation.mutate(r.id)}
                        >
                          触发运行
                        </Button>
                      ),
                    },
                  ]}
                />
              ),
            },
            {
              key: 'dag',
              label: 'DAG 编排与 YAML 配置',
              children: <PipelineDagEditor yamlValue={yamlConfig} onYamlChange={setYamlConfig} />,
            },
            {
              key: 'runs',
              label: `运行历史 (${jobsQuery.data?.total ?? 0})`,
              children: (
                <PipelineRunsTable
                  items={jobsQuery.data?.items ?? []}
                  loading={jobsQuery.isFetching}
                  defaultPipelineId={pipelinesQuery.data?.[0]?.id}
                  onViewLog={setLogJob}
                  onCancelJob={(jobId) => cancelJobMutation.mutate(jobId)}
                  onRerunPipeline={(pipelineId) => triggerMutation.mutate(pipelineId)}
                />
              ),
            },
            {
              key: 'workspaces',
              label: `本地工作区 (${workspacesQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={workspacesQuery.isFetching}
                  dataSource={workspacesQuery.data ?? []}
                  columns={[
                    { title: '工作区名称', dataIndex: 'name' },
                    { title: '仓库 / 路径', dataIndex: 'repo_url', ellipsis: true },
                    { title: '默认分支', dataIndex: 'default_branch', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                    {
                      title: '操作',
                      width: 110,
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
              ),
            },
            {
              key: 'artifacts',
              label: `执行产物与 Allure (${artifactsQuery.data?.length ?? 0})`,
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={artifactsQuery.isFetching}
                  dataSource={artifactsQuery.data ?? []}
                  columns={[
                    { title: '产物名称', dataIndex: 'name' },
                    { title: '类型', dataIndex: 'kind', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '大小', dataIndex: 'size_bytes', width: 100, render: (v: number) => formatBytes(v) },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 120,
                      render: (_, r) => (
                        <Button
                          size="small"
                          type="link"
                          icon={<DownloadOutlined />}
                          href={pipelinesApi.artifactDownloadUrl(projectId, r.id)}
                          target="_blank"
                        >
                          下载 / 查看
                        </Button>
                      ),
                    },
                  ]}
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
        onClose={() => setModalMode(null)}
      />

      <JobLogDrawer job={logJob} onClose={() => setLogJob(null)} />
    </div>
  );
}
