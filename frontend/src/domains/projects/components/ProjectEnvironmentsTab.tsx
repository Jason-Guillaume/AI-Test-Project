/**
 * 项目环境配置标签页：管理项目的运行环境与 Base URL。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Input, Popconfirm, Space, Switch, Table, Tag } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { EnvironmentOut } from '@/shared/api/types';

interface ProjectEnvironmentsTabProps {
  projectId: number;
  items: EnvironmentOut[];
}

export function ProjectEnvironmentsTab({ projectId, items }: ProjectEnvironmentsTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();

  const createEnv = useMutation({
    mutationFn: (v: { name: string; base_url: string; is_default?: boolean; is_production?: boolean }) =>
      projectsApi.createEnvironment(projectId, {
        name: v.name,
        base_url: v.base_url,
        is_default: Boolean(v.is_default),
        is_production: Boolean(v.is_production),
      }),
    onSuccess: () => {
      message.success('环境已新增');
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.environments(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const updateEnv = useMutation({
    mutationFn: ({ envId, patch }: { envId: number; patch: { is_default?: boolean; is_production?: boolean } }) =>
      projectsApi.updateEnvironment(projectId, envId, patch),
    onSuccess: () => {
      message.success('环境配置已更新');
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.environments(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={14}>
      <Form form={form} layout="inline" onFinish={(v) => createEnv.mutate(v)}>
        <Form.Item name="name" rules={[{ required: true, message: '环境名' }]}>
          <Input placeholder="环境名称（如 staging）" style={{ width: 145 }} />
        </Form.Item>
        <Form.Item name="base_url" rules={[{ required: true, message: 'Base URL' }]}>
          <Input placeholder="https://api.example.com" style={{ width: 200 }} />
        </Form.Item>
        <Form.Item name="is_default" valuePropName="checked">
          <Switch checkedChildren="默认" unCheckedChildren="普通" />
        </Form.Item>
        <Form.Item name="is_production" valuePropName="checked">
          <Switch checkedChildren="生产" unCheckedChildren="非生产" />
        </Form.Item>
        <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={createEnv.isPending}>
          添加
        </Button>
      </Form>
      <Table
        scroll={{ x: 700 }}
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '名称', dataIndex: 'name', width: 115 },
          { title: 'Base URL', dataIndex: 'base_url', ellipsis: true },
          {
            title: '默认',
            dataIndex: 'is_default',
            width: 80,
            render: (v: boolean, r) =>
              v ? (
                <Tag color="blue">默认</Tag>
              ) : (
                <Button size="small" type="link" onClick={() => updateEnv.mutate({ envId: r.id, patch: { is_default: true } })}>
                  设为默认
                </Button>
              ),
          },
          {
            title: '生产保护',
            dataIndex: 'is_production',
            width: 85,
            render: (v: boolean, r) => (
              <Switch
                size="small"
                checked={v}
                onChange={(checked) => updateEnv.mutate({ envId: r.id, patch: { is_production: checked } })}
              />
            ),
          },
          {
            title: '操作',
            width: 65,
            render: (_, r) => (
              <Popconfirm
                title="确认删除该环境？"
                onConfirm={() =>
                  void projectsApi
                    .deleteEnvironment(projectId, r.id)
                    .then(() => {
                      message.success('已删除');
                      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.environments(projectId) });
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
