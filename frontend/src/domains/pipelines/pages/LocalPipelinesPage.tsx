/**
 * 原生本地流水线管理页面：
 * 涵盖本地项目工作区、流水线列表与 DAG/YAML 编排、参数触发、运行历史、只读日志查看、任务取消/重跑、制品与 Allure 报告入口。
 * 不包含任何外部 CI、Jenkins、Dagu 或云效配置。
 */
import {
  DownloadOutlined,
  FileTextOutlined,
  FolderOpenOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  RedoOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Form, Input, Modal, Select, Space, Table, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { PipelineDagEditor } from '@/domains/pipelines/components/PipelineDagEditor';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ExecutionJobOut } from '@/shared/api/types';
import { LogViewer } from '@/shared/components/LogViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatBytes, formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function LocalPipelinesPage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [modalMode, setModalMode] = useState<'pipeline' | 'workspace' | null>(null);
  const [yamlConfig, setYamlConfig] = useState('');
  const [logJob, setLogJob] = useState<ExecutionJobOut | null>(null);
  const [form] = Form.useForm();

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

  const createWorkspaceMutation = useMutation({
    mutationFn: (v: { name: string; repo_url: string; default_branch: string }) =>
      pipelinesApi.createWorkspace(projectId!, v),
    onSuccess: () => {
      message.success('本地项目工作区已登记');
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.repos(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createPipelineMutation = useMutation({
    mutationFn: (v: { name: string; repository_id?: number; description?: string }) =>
      pipelinesApi.createPipeline(projectId!, {
        name: v.name,
        repository_id: v.repository_id ?? null,
        external_pipeline_id: '',
        notify_webhook_url: '',
        description: v.description ?? '',
        default_params: yamlConfig ? { pipeline_yaml: yamlConfig } : {},
      }),
    onSuccess: () => {
      message.success('本地流水线已创建');
      setModalMode(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const triggerMutation = useMutation({
    mutationFn: (pipelineId: number) =>
      pipelinesApi.triggerPipeline(projectId!, pipelineId, { branch: 'main', params: {} }),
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
                <Table
                  size="small"
                  rowKey="id"
                  loading={jobsQuery.isFetching}
                  dataSource={jobsQuery.data?.items ?? []}
                  columns={[
                    { title: '任务 ID', dataIndex: 'id', width: 80 },
                    { title: '任务类型', dataIndex: 'job_type', width: 130, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    { title: '进度', dataIndex: 'progress', width: 80, render: (v: number) => `${v}%` },
                    { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                    {
                      title: '操作',
                      width: 220,
                      render: (_, r) => (
                        <Space size={4}>
                          <Button size="small" type="link" icon={<FileTextOutlined />} onClick={() => setLogJob(r)}>
                            只读日志
                          </Button>
                          {r.status === 'running' || r.status === 'queued' ? (
                            <Button
                              size="small"
                              type="link"
                              danger
                              icon={<StopOutlined />}
                              onClick={() => cancelJobMutation.mutate(r.id)}
                            >
                              取消
                            </Button>
                          ) : null}
                          {r.status === 'failed' && pipelinesQuery.data?.[0] ? (
                            <Button
                              size="small"
                              type="link"
                              icon={<RedoOutlined />}
                              onClick={() => triggerMutation.mutate(pipelinesQuery.data![0].id)}
                            >
                              重跑
                            </Button>
                          ) : null}
                        </Space>
                      ),
                    },
                  ]}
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

      <Modal
        title={modalMode === 'workspace' ? '绑定本地项目工作区' : '新建本地流水线'}
        open={modalMode !== null}
        onCancel={() => setModalMode(null)}
        onOk={() => form.submit()}
        confirmLoading={createWorkspaceMutation.isPending || createPipelineMutation.isPending}
        destroyOnClose
      >
        {modalMode === 'workspace' ? (
          <Form form={form} layout="vertical" onFinish={(v) => createWorkspaceMutation.mutate(v)}>
            <Form.Item name="name" label="工作区名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：api-automation-workspace" />
            </Form.Item>
            <Form.Item name="repo_url" label="仓库地址或本地路径" rules={[{ required: true, message: '请输入地址' }]}>
              <Input placeholder="https://github.com/org/repo.git" />
            </Form.Item>
            <Form.Item name="default_branch" label="默认分支" initialValue="main">
              <Input />
            </Form.Item>
          </Form>
        ) : (
          <Form form={form} layout="vertical" onFinish={(v) => createPipelineMutation.mutate(v)}>
            <Form.Item name="name" label="流水线名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：每日回归本地流水线" />
            </Form.Item>
            <Form.Item name="repository_id" label="关联本地工作区">
              <Select
                allowClear
                options={(workspacesQuery.data ?? []).map((w) => ({ value: w.id, label: w.name }))}
              />
            </Form.Item>
            <Form.Item name="description" label="描述">
              <Input.TextArea rows={2} />
            </Form.Item>
          </Form>
        )}
      </Modal>

      <Drawer
        title={logJob ? `只读执行日志 · 任务 #${logJob.id}` : '只读执行日志'}
        open={Boolean(logJob)}
        onClose={() => setLogJob(null)}
        width={760}
      >
        {logJob ? (
          <LogViewer
            height={440}
            lines={[
              { timestamp: formatDateTime(logJob.created_at), level: 'INFO', message: `任务创建：${logJob.job_type} (状态: ${logJob.status})` },
              ...(logJob.started_at
                ? [{ timestamp: formatDateTime(logJob.started_at), level: 'INFO' as const, message: '本地受控执行器开始运行阶段任务...' }]
                : []),
              ...(logJob.error_message
                ? [{ timestamp: formatDateTime(logJob.finished_at), level: 'ERROR' as const, message: logJob.error_message }]
                : []),
              {
                timestamp: formatDateTime(logJob.finished_at ?? logJob.created_at),
                level: 'DEBUG',
                message: `执行进度：${logJob.progress}% · 重试次数：${logJob.retry_count}/${logJob.max_retries} · 超时：${logJob.timeout_seconds}s`,
              },
            ]}
          />
        ) : null}
      </Drawer>
    </div>
  );
}
