/**
 * 项目配置抽屉：集中管理单个项目的环境配置、加密凭据、授权出站目标与项目成员。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Form, Input, InputNumber, Popconfirm, Select, Space, Switch, Table, Tabs, Tag } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectOut } from '@/shared/api/types';

export function ProjectConfigDrawer({
  project,
  onClose,
}: {
  project: ProjectOut | null;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [envForm] = Form.useForm();
  const [credForm] = Form.useForm();
  const [targetForm] = Form.useForm();
  const projectId = project?.id ?? 0;

  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => projectsApi.listEnvironments(projectId),
    enabled: Boolean(project),
  });
  const credsQuery = useQuery({
    queryKey: queryKeys.projects.credentials(projectId),
    queryFn: () => projectsApi.listCredentials(projectId),
    enabled: Boolean(project),
  });
  const targetsQuery = useQuery({
    queryKey: queryKeys.projects.targets(projectId),
    queryFn: () => projectsApi.listTargets(projectId),
    enabled: Boolean(project),
  });
  const membersQuery = useQuery({
    queryKey: queryKeys.projects.members(projectId),
    queryFn: () => projectsApi.listMembers(projectId),
    enabled: Boolean(project),
  });

  const createEnv = useMutation({
    mutationFn: (v: { name: string; base_url: string; is_default?: boolean }) =>
      projectsApi.createEnvironment(projectId, {
        name: v.name,
        base_url: v.base_url,
        is_default: Boolean(v.is_default),
        is_production: false,
      }),
    onSuccess: () => {
      message.success('环境已新增');
      envForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.environments(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createCred = useMutation({
    mutationFn: (v: { name: string; kind: 'api_key' | 'bearer_token' | 'basic_auth' | 'ssh_key' | 'webhook_secret' | 'other'; secret_value: string }) =>
      projectsApi.createCredential(projectId, { ...v, description: '' }),
    onSuccess: () => {
      message.success('加密凭据已保存');
      credForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.credentials(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createTarget = useMutation({
    mutationFn: (v: { scheme: 'http' | 'https'; host: string; port: number; allow_active_scan?: boolean; note?: string }) =>
      projectsApi.createTarget(projectId, { ...v, allow_active_scan: Boolean(v.allow_active_scan), note: v.note ?? '' }),
    onSuccess: () => {
      message.success('授权目标已添加');
      targetForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.targets(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Drawer
      title={project ? `项目配置 · ${project.name} (${project.key})` : '项目配置'}
      open={Boolean(project)}
      onClose={onClose}
      width={720}
      destroyOnClose
    >
      <Tabs
        items={[
          {
            key: 'environments',
            label: `环境 (${envsQuery.data?.length ?? 0})`,
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={14}>
                <Form form={envForm} layout="inline" onFinish={(v) => createEnv.mutate(v)}>
                  <Form.Item name="name" rules={[{ required: true, message: '环境名' }]}>
                    <Input placeholder="环境名称（如 staging）" style={{ width: 150 }} />
                  </Form.Item>
                  <Form.Item name="base_url" rules={[{ required: true, message: 'Base URL' }]}>
                    <Input placeholder="https://api.example.com" style={{ width: 240 }} />
                  </Form.Item>
                  <Form.Item name="is_default" valuePropName="checked">
                    <Switch checkedChildren="默认" unCheckedChildren="普通" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={createEnv.isPending}>
                    添加
                  </Button>
                </Form>
                <Table
                  size="small"
                  rowKey="id"
                  pagination={false}
                  dataSource={envsQuery.data ?? []}
                  columns={[
                    { title: '名称', dataIndex: 'name', width: 130 },
                    { title: 'Base URL', dataIndex: 'base_url', ellipsis: true },
                    { title: '默认', dataIndex: 'is_default', width: 70, render: (v: boolean) => (v ? <Tag color="blue">默认</Tag> : '-') },
                    {
                      title: '操作',
                      width: 70,
                      render: (_, r) => (
                        <Popconfirm
                          title="确认删除该环境？"
                          onConfirm={() =>
                            void projectsApi.deleteEnvironment(projectId, r.id).then(() => {
                              message.success('已删除');
                              void queryClient.invalidateQueries({ queryKey: queryKeys.projects.environments(projectId) });
                            })
                          }
                        >
                          <Button type="text" danger size="small" icon={<DeleteOutlined />} />
                        </Popconfirm>
                      ),
                    },
                  ]}
                />
              </Space>
            ),
          },
          {
            key: 'credentials',
            label: `加密凭据 (${credsQuery.data?.length ?? 0})`,
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={14}>
                <Form form={credForm} layout="inline" onFinish={(v) => createCred.mutate(v)}>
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
                  size="small"
                  rowKey="id"
                  pagination={false}
                  dataSource={credsQuery.data ?? []}
                  columns={[
                    { title: '名称', dataIndex: 'name' },
                    { title: '类型', dataIndex: 'kind', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '脱敏预览', dataIndex: 'masked_preview', width: 150 },
                    {
                      title: '操作',
                      width: 70,
                      render: (_, r) => (
                        <Button
                          type="text"
                          danger
                          size="small"
                          icon={<DeleteOutlined />}
                          onClick={() =>
                            void projectsApi.deleteCredential(projectId, r.id).then(() => {
                              message.success('已删除');
                              void queryClient.invalidateQueries({ queryKey: queryKeys.projects.credentials(projectId) });
                            })
                          }
                        />
                      ),
                    },
                  ]}
                />
              </Space>
            ),
          },
          {
            key: 'targets',
            label: `授权目标 (${targetsQuery.data?.length ?? 0})`,
            children: (
              <Space direction="vertical" style={{ width: '100%' }} size={14}>
                <Form form={targetForm} layout="inline" onFinish={(v) => createTarget.mutate(v)}>
                  <Form.Item name="scheme" initialValue="http">
                    <Select style={{ width: 85 }} options={[{ value: 'http' }, { value: 'https' }]} />
                  </Form.Item>
                  <Form.Item name="host" rules={[{ required: true, message: '主机名' }]}>
                    <Input placeholder="example.com 或 127.0.0.1" style={{ width: 180 }} />
                  </Form.Item>
                  <Form.Item name="port" initialValue={80}>
                    <InputNumber min={1} max={65535} style={{ width: 80 }} />
                  </Form.Item>
                  <Form.Item name="allow_active_scan" valuePropName="checked">
                    <Switch checkedChildren="主动扫描" unCheckedChildren="仅被动" />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={createTarget.isPending}>
                    添加
                  </Button>
                </Form>
                <Table
                  size="small"
                  rowKey="id"
                  pagination={false}
                  dataSource={targetsQuery.data ?? []}
                  columns={[
                    { title: '目标地址', render: (_, r) => `${r.scheme}://${r.host}:${r.port}` },
                    { title: '主动扫描', dataIndex: 'allow_active_scan', width: 90, render: (v: boolean) => (v ? <Tag color="orange">允许</Tag> : <Tag>禁止</Tag>) },
                    {
                      title: '操作',
                      width: 70,
                      render: (_, r) => (
                        <Button
                          type="text"
                          danger
                          size="small"
                          icon={<DeleteOutlined />}
                          onClick={() =>
                            void projectsApi.deleteTarget(projectId, r.id).then(() => {
                              message.success('已删除');
                              void queryClient.invalidateQueries({ queryKey: queryKeys.projects.targets(projectId) });
                            })
                          }
                        />
                      ),
                    },
                  ]}
                />
              </Space>
            ),
          },
          {
            key: 'members',
            label: `成员 (${membersQuery.data?.length ?? 0})`,
            children: (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={membersQuery.data ?? []}
                columns={[
                  { title: '用户名', dataIndex: 'username' },
                  { title: '姓名', dataIndex: 'full_name' },
                  { title: '邮箱', dataIndex: 'email' },
                  { title: '角色', dataIndex: 'role', width: 100, render: (v: string) => <Tag color="blue">{v}</Tag> },
                ]}
              />
            ),
          },
        ]}
      />
    </Drawer>
  );
}
