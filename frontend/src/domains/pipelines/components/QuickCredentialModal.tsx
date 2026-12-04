/**
 * 流水线一站式配置：在登记 Git 仓库上下文内直接新建并绑定项目凭据（复用 projects/credentials 加密存储）。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Form, Input, Modal, Select } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { CredentialOut } from '@/shared/api/types';

export function QuickCredentialModal({
  projectId,
  open,
  onCancel,
  onCreated,
}: {
  projectId: number;
  open: boolean;
  onCancel: () => void;
  onCreated: (cred: CredentialOut) => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();

  const createMutation = useMutation({
    mutationFn: (v: {
      name: string;
      kind: 'api_key' | 'bearer_token' | 'basic_auth' | 'ssh_key' | 'webhook_secret' | 'other';
      secret_value: string;
      description?: string;
    }) => projectsApi.createCredential(projectId, { ...v, description: v.description ?? '' }),
    onSuccess: (cred) => {
      message.success(`凭据「${cred.name}」已加密保存并自动绑定`);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.credentials(projectId) });
      onCreated(cred);
      onCancel();
    },
    onError: (e) => message.error(getErrorMessage(e, '创建凭据失败')),
  });

  return (
    <Modal
      title="新建并绑定项目凭据"
      open={open}
      onCancel={() => {
        form.resetFields();
        onCancel();
      }}
      onOk={() => form.submit()}
      confirmLoading={createMutation.isPending}
      destroyOnHidden
    >
      <Form
        name="quick_credential_form"
        form={form}
        layout="vertical"
        initialValues={{ kind: 'bearer_token' }}
        onFinish={(v) => createMutation.mutate(v)}
      >
        <Form.Item name="name" label="凭据名称" rules={[{ required: true, message: '请输入凭据名称' }]}>
          <Input placeholder="例如：codeup-readonly-token" />
        </Form.Item>
        <Form.Item name="kind" label="凭据类型" rules={[{ required: true }]}>
          <Select
            options={[
              { value: 'bearer_token', label: '访问令牌 (Bearer / PAT)' },
              { value: 'basic_auth', label: '账号密码 (user:pass)' },
              { value: 'ssh_key', label: 'SSH 私钥' },
              { value: 'api_key', label: 'API Key' },
            ]}
          />
        </Form.Item>
        <Form.Item name="secret_value" label="密文内容（写入后自动加密且不再明文回显）" rules={[{ required: true, message: '请输入密文' }]}>
          <Input.Password placeholder="输入 Token 或私钥内容" />
        </Form.Item>
        <Form.Item name="description" label="用途说明">
          <Input placeholder="例如：仅用于代码仓库只读拉取" />
        </Form.Item>
      </Form>
    </Modal>
  );
}
