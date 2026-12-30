/**
 * 本地流水线、授权本地项目与远端 Git 仓库创建弹窗。
 * 修复原实现未绑定真实 LocalProject 且硬编码关闭调度/通知的问题。
 */
import { PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Input, Modal, Select, Space, Switch } from 'antd';
import { useState } from 'react';
import { QuickCredentialModal } from './QuickCredentialModal';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { GitRepoOut, Schemas } from '@/shared/api/types';

export type PipelineModalMode = 'pipeline' | 'workspace' | 'local_project' | null;

interface PipelineCreateModalProps {
  projectId: number;
  mode: PipelineModalMode;
  yamlConfig: string;
  workspaces: GitRepoOut[];
  localProjects: Schemas['LocalProjectOut'][];
  channels: Schemas['NotificationChannelOut'][];
  onClose: () => void;
}

const DEFAULT_PIPELINE_YAML = `steps:
  - id: api_test
    name: API 回归测试
    command: [python, -m, pytest, --junitxml=junit.xml, --alluredir=allure-results]
    timeout_seconds: 1800
    junit_xml_paths: [junit.xml]
    allure_results_dir: allure-results
`;

export function PipelineCreateModal({
  projectId,
  mode,
  yamlConfig,
  workspaces,
  localProjects,
  channels,
  onClose,
}: PipelineCreateModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [credModalOpen, setCredModalOpen] = useState(false);
  const credentialsQuery = useQuery({
    queryKey: queryKeys.projects.credentials(projectId),
    queryFn: () => projectsApi.listCredentials(projectId),
    enabled: Boolean(projectId) && mode === 'workspace',
  });
  const handleClose = () => {
    form.resetFields();
    onClose();
  };
  const createWorkspaceMutation = useMutation({
    mutationFn: (v: { name: string; repo_url: string; default_branch: string; credential_id?: number | null }) =>
      pipelinesApi.createWorkspace(projectId, {
        ...v,
        credential_id: v.credential_id ?? null,
      }),
    onSuccess: () => {
      message.success('远端 Git 仓库已登记');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.repos(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createLocalProjectMutation = useMutation({
    mutationFn: (v: { name: string; root_path: string; default_branch: string; remote_git_url?: string }) =>
      pipelinesApi.createLocalProject(projectId, {
        name: v.name,
        root_path: v.root_path,
        default_branch: v.default_branch || 'main',
        remote_git_url: v.remote_git_url || '',
        env_vars: {},
        secret_env_vars: {},
        runtime_config: {},
        artifact_globs: [],
        description: '',
      }),
    onSuccess: () => {
      message.success('授权本地项目已注册');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: ['local-projects', projectId] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createPipelineMutation = useMutation({
    mutationFn: (v: {
      name: string;
      local_project_id?: number;
      repository_id?: number;
      schedule_enabled?: boolean;
      schedule_cron?: string;
      schedule_timezone?: string;
      schedule_branch?: string;
      notify_channel_id?: number;
      description?: string;
    }) =>
      pipelinesApi.createPipeline(projectId, {
        name: v.name,
        local_project_id: v.local_project_id ?? null,
        repository_id: v.repository_id ?? null,
        definition_format: 'yaml',
        definition_yaml: yamlConfig.trim() || DEFAULT_PIPELINE_YAML,
        default_params: {},
        fail_fast: true,
        timeout_seconds: 1800,
        max_retries: 0,
        is_idempotent: true,
        require_approval: false,
        schedule_cron: v.schedule_cron?.trim() ?? '',
        schedule_enabled: Boolean(v.schedule_enabled),
        schedule_timezone: v.schedule_timezone || 'Asia/Shanghai',
        schedule_branch: v.schedule_branch?.trim() ?? '',
        schedule_overlap_policy: 'skip',
        schedule_misfire_grace_seconds: 300,
        notify_webhook_url: '',
        notify_channel_id: v.notify_channel_id ?? null,
        notify_on_events: ['succeeded', 'failed', 'timed_out'],
        notify_mention_all: false,
        report_share_ttl_hours: 168,
        description: v.description ?? '',
      }),
    onSuccess: (_, v) => {
      message.success(v.local_project_id || v.repository_id ? '本地流水线已创建' : '草稿已保存，请在编排与代码源中补绑代码源');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const title =
    mode === 'workspace' ? '登记远端 Git / Codeup 仓库' : mode === 'local_project' ? '注册授权本地项目' : '新建本地流水线';

  return (
    <>
    <Modal
      title={title}
      open={mode !== null}
      onCancel={handleClose}
      onOk={() => form.submit()}
      confirmLoading={
        createWorkspaceMutation.isPending || createLocalProjectMutation.isPending || createPipelineMutation.isPending
      }
      destroyOnHidden
    >
      {mode === 'workspace' ? (
        <Form form={form} layout="vertical" onFinish={(v) => createWorkspaceMutation.mutate(v)}>
          <Form.Item name="name" label="仓库名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：codeup-api-regression" />
          </Form.Item>
          <Form.Item name="repo_url" label="远端仓库地址（禁止内嵌凭据）" rules={[{ required: true, message: '请输入地址' }]}>
            <Input placeholder="https://codeup.aliyun.com/org/api-tests.git" />
          </Form.Item>
          <Form.Item name="default_branch" label="默认分支" initialValue="main">
            <Input />
          </Form.Item>
          <Form.Item label="Git 拉取凭据（一站式绑定，复用项目加密凭据库）">
            <Space.Compact style={{ width: '100%' }}>
              <Form.Item name="credential_id" noStyle>
                <Select
                  allowClear
                  style={{ width: '100%' }}
                  placeholder="可选：绑定项目凭据用于私有仓库拉取"
                  options={(credentialsQuery.data ?? []).map((c) => ({ value: c.id, label: `${c.name} (${c.kind})` }))}
                />
              </Form.Item>
              <Button icon={<PlusOutlined />} onClick={() => setCredModalOpen(true)}>
                新建凭据
              </Button>
            </Space.Compact>
          </Form.Item>
        </Form>
      ) : mode === 'local_project' ? (
        <Form form={form} layout="vertical" onFinish={(v) => createLocalProjectMutation.mutate(v)}>
          <Form.Item name="name" label="本地项目名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：api-automation-local" />
          </Form.Item>
          <Form.Item name="root_path" label="授权本地目录路径" rules={[{ required: true, message: '请输入路径' }]}>
            <Input placeholder="/data/workspaces/api-tests" />
          </Form.Item>
          <Form.Item name="default_branch" label="默认分支" initialValue="main">
            <Input />
          </Form.Item>
          <Form.Item name="remote_git_url" label="可选远端 Git 地址">
            <Input placeholder="https://codeup.aliyun.com/org/api-tests.git" />
          </Form.Item>
        </Form>
      ) : (
        <Form form={form} layout="vertical" onFinish={(v) => createPipelineMutation.mutate(v)}>
          <Form.Item name="name" label="流水线名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：每日接口回归流水线" />
          </Form.Item>
          <Form.Item name="local_project_id" label="绑定授权本地项目" extra="仅存草稿可留空。同时绑定时，优先从远端检出代码。">
            <Select
              allowClear
              placeholder="选择授权本地项目"
              options={localProjects.map((lp) => ({ value: lp.id, label: `${lp.name} (${lp.default_branch})` }))}
            />
          </Form.Item>
          <Form.Item name="repository_id" label="绑定远端 Git / Codeup 仓库">
            <Select
              allowClear
              placeholder="选择远端 Git 仓库"
              options={workspaces.map((w) => ({ value: w.id, label: `${w.name} (${w.default_branch})` }))}
            />
          </Form.Item>
          <Form.Item name="schedule_branch" label="默认构建分支" initialValue="main">
            <Input placeholder="例如：test 或 main" />
          </Form.Item>
          <Form.Item name="schedule_enabled" label="启用定时构建" valuePropName="checked" initialValue={false}>
            <Switch />
          </Form.Item>
          <Form.Item name="schedule_cron" label="Cron 表达式（5 段）" dependencies={['schedule_enabled']} rules={[({ getFieldValue }) => ({
            required: Boolean(getFieldValue('schedule_enabled')), whitespace: true, message: '启用定时构建前请输入 Cron 表达式',
          })]}>
            <Input placeholder="例如：0 9 * * *（每日 09:00）" />
          </Form.Item>
          <Form.Item name="notify_channel_id" label="飞书通知渠道（可选）">
            <Select
              allowClear
              placeholder="选择已配置的飞书通知渠道"
              options={channels.map((ch) => ({ value: ch.id, label: ch.name }))}
            />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      )}
    </Modal>
    <QuickCredentialModal
      projectId={projectId}
      open={credModalOpen}
      onCancel={() => setCredModalOpen(false)}
      onCreated={(cred) => form.setFieldValue('credential_id', cred.id)}
    />
    </>
  );
}
