/**
 * 本地流水线与工作区创建弹窗：支持绑定本地项目工作区和新建原生本地流水线。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Form, Input, Modal, Select } from 'antd';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { GitRepoOut } from '@/shared/api/types';

export type PipelineModalMode = 'pipeline' | 'workspace' | null;

interface PipelineCreateModalProps {
  projectId: number;
  mode: PipelineModalMode;
  yamlConfig: string;
  workspaces: GitRepoOut[];
  onClose: () => void;
}

export function PipelineCreateModal({
  projectId,
  mode,
  yamlConfig,
  workspaces,
  onClose,
}: PipelineCreateModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();

  const handleClose = () => {
    form.resetFields();
    onClose();
  };

  const createWorkspaceMutation = useMutation({
    mutationFn: (v: { name: string; repo_url: string; default_branch: string }) =>
      pipelinesApi.createWorkspace(projectId, v),
    onSuccess: () => {
      message.success('本地项目工作区已登记');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.repos(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createPipelineMutation = useMutation({
    mutationFn: (v: { name: string; repository_id?: number; description?: string }) =>
      pipelinesApi.createPipeline(projectId, {
        name: v.name,
        repository_id: v.repository_id ?? null,
        definition_format: 'yaml',
        definition_yaml: yamlConfig,
        default_params: {},
        fail_fast: true,
        timeout_seconds: 600,
        max_retries: 0,
        is_idempotent: true,
        require_approval: false,
        schedule_cron: '',
        schedule_enabled: false,
        notify_webhook_url: '',
        description: v.description ?? '',
      }),
    onSuccess: () => {
      message.success('本地流水线已创建');
      handleClose();
      void queryClient.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Modal
      title={mode === 'workspace' ? '绑定本地项目工作区' : '新建本地流水线'}
      open={mode !== null}
      onCancel={handleClose}
      onOk={() => form.submit()}
      confirmLoading={createWorkspaceMutation.isPending || createPipelineMutation.isPending}
      destroyOnHidden
    >
      {mode === 'workspace' ? (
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
            <Select allowClear options={workspaces.map((w) => ({ value: w.id, label: w.name }))} />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}
