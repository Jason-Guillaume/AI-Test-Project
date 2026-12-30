/**
 * 项目加密凭据标签页：管理项目的 API Key、Bearer Token 等加密凭据。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Input, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { CredentialOut } from '@/shared/api/types';

interface CredentialFormValues {
  name: string;
  kind: 'api_key' | 'bearer_token' | 'basic_auth' | 'ssh_key' | 'webhook_secret' | 'other';
  secret_value: string;
}

interface ProjectCredentialsTabProps {
  projectId: number;
  items: CredentialOut[];
}

export function ProjectCredentialsTab({ projectId, items }: ProjectCredentialsTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<CredentialFormValues>();

  const createCred = useMutation({
    mutationFn: (v: CredentialFormValues) =>
      projectsApi.createCredential(projectId, { ...v, description: '' }),
    onSuccess: () => {
      message.success('加密凭据已保存');
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.credentials(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={14}>
      <Form form={form} layout="inline" onFinish={(v) => createCred.mutate(v)}>
        <Form.Item name="name" rules={[{ required: true, message: '名称' }]}>
          <Input placeholder="凭据名称" style={{ width: 140 }} />
        </Form.Item>
        <Form.Item name="kind" initialValue="api_key">
          <Select
            style={{ width: 120 }}
            options={[
              { value: 'api_key', label: 'API Key' },
              { value: 'bearer_token', label: 'Bearer' },
              { value: 'basic_auth', label: 'Basic' },
            ]}
          />
        </Form.Item>
        <Form.Item name="secret_value" rules={[{ required: true, message: '密钥值' }]}>
          <Input.Password placeholder="输入密钥（加密存储）" style={{ width: 200 }} />
        </Form.Item>
        <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={createCred.isPending}>
          保存
        </Button>
      </Form>
      <Table
        scroll={{ x: 700 }}
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '名称', dataIndex: 'name' },
          { title: '类型', dataIndex: 'kind', width: 110, render: (v: string) => <Tag>{v}</Tag> },
          { title: '脱敏预览', dataIndex: 'masked_value', width: 150 },
          {
            title: '操作',
            width: 70,
            render: (_, r) => (
              <Popconfirm
                title="确认删除该加密凭据？"
                onConfirm={() =>
                  void projectsApi
                    .deleteCredential(projectId, r.id)
                    .then(() => {
                      message.success('已删除');
                      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.credentials(projectId) });
                    })
                    .catch((e) => message.error(getErrorMessage(e)))
                }
              >
                <Button type="text" danger size="small" icon={<DeleteOutlined />} />
              </Popconfirm>
            ),
          },
        ]}
      />
    </Space>
  );
}
