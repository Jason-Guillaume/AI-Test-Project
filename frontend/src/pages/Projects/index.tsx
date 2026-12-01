/**
 * 项目管理页面：项目 CRUD、归档/恢复，及项目详情抽屉（成员 RBAC、环境、加密凭据、授权出站目标）。
 */
import { PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProDescriptions,
  ProFormDigit,
  ProFormSelect,
  ProFormSwitch,
  ProFormText,
  ProFormTextArea,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Space, Table, Tabs, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import {
  organizationsApi,
  projectsApi,
  type AuthorizedTargetOut,
  type CredentialOut,
  type EnvironmentOut,
  type ProjectMemberOut,
  type ProjectOut,
} from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';

export function ProjectsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [selectedProject, setSelectedProject] = useState<ProjectOut | null>(null);

  const orgsQuery = useQuery({
    queryKey: ['organizations', 'all-for-select'],
    queryFn: () => organizationsApi.list({ page: 1, page_size: 100 }),
  });

  const membersQuery = useQuery({
    queryKey: ['project', selectedProject?.id, 'members'],
    queryFn: () => projectsApi.listMembers(selectedProject!.id),
    enabled: selectedProject !== null,
  });

  const envsQuery = useQuery({
    queryKey: ['project', selectedProject?.id, 'environments'],
    queryFn: () => projectsApi.listEnvironments(selectedProject!.id),
    enabled: selectedProject !== null,
  });

  const credsQuery = useQuery({
    queryKey: ['project', selectedProject?.id, 'credentials'],
    queryFn: () => projectsApi.listCredentials(selectedProject!.id),
    enabled: selectedProject !== null,
  });

  const targetsQuery = useQuery({
    queryKey: ['project', selectedProject?.id, 'targets'],
    queryFn: () => projectsApi.listTargets(selectedProject!.id),
    enabled: selectedProject !== null,
  });

  const columns: ProColumns<ProjectOut>[] = [
    { title: '项目名称', dataIndex: 'name' },
    { title: '项目标识 (Key)', dataIndex: 'key', search: false, render: (v) => <Tag color="purple">{v}</Tag> },
    { title: '所属组织 ID', dataIndex: 'organization_id', search: false, width: 110 },
    { title: '我的角色', dataIndex: 'my_role', search: false, width: 100, render: (v) => <Tag color="blue">{v}</Tag> },
    {
      title: '状态',
      dataIndex: 'archived_at',
      search: false,
      width: 100,
      render: (_, row) => (row.archived_at ? <Tag color="default">已归档</Tag> : <Tag color="green">活跃</Tag>),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      search: false,
      width: 180,
      render: (_, row) => dayjs(row.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
    {
      title: '操作',
      valueType: 'option',
      width: 220,
      render: (_, row) => [
        <a key="detail" onClick={() => setSelectedProject(row)}>
          配置与详情
        </a>,
        row.my_role === 'owner' ? (
          <a
            key="archive"
            onClick={async () => {
              try {
                if (row.archived_at) {
                  await projectsApi.restore(row.id);
                  message.success('项目已恢复');
                } else {
                  await projectsApi.archive(row.id);
                  message.success('项目已归档');
                }
                void actionRef.current?.reload();
              } catch (err) {
                message.error(getErrorMessage(err));
              }
            }}
          >
            {row.archived_at ? '恢复' : '归档'}
          </a>
        ) : null,
        row.my_role === 'owner' ? (
          <Popconfirm
            key="delete"
            title="确认软删除该项目？"
            onConfirm={async () => {
              try {
                await projectsApi.remove(row.id);
                message.success('项目已删除');
                void actionRef.current?.reload();
              } catch (err) {
                message.error(getErrorMessage(err));
              }
            }}
          >
            <a style={{ color: '#ff4d4f' }}>删除</a>
          </Popconfirm>
        ) : null,
      ],
    },
  ];

  return (
    <PageShell title="项目管理" subTitle="项目空间、RBAC 成员、测试环境、加密凭据与授权目标管理">
      <ProTable<ProjectOut>
        rowKey="id"
        actionRef={actionRef}
        columns={columns}
        search={{ labelWidth: 'auto' }}
        request={async (params) => {
          const res = await projectsApi.list({
            page: params.current || 1,
            page_size: params.pageSize || 20,
            keyword: params.name as string | undefined,
            include_archived: true,
          });
          return { data: res.items, total: res.total, success: true };
        }}
        toolBarRender={() => [
          <ModalForm
            key="create"
            title="新建项目"
            trigger={
              <Button type="primary" icon={<PlusOutlined />}>
                新建项目
              </Button>
            }
            modalProps={{ destroyOnClose: true }}
            onFinish={async (values) => {
              try {
                await projectsApi.create({
                  organization_id: Number(values.organization_id),
                  name: values.name as string,
                  key: (values.key as string).toUpperCase(),
                  description: (values.description as string) || '',
                });
                message.success('项目创建成功');
                void actionRef.current?.reload();
                void queryClient.invalidateQueries({ queryKey: ['dashboard'] });
                return true;
              } catch (err) {
                message.error(getErrorMessage(err));
                return false;
              }
            }}
          >
            <ProFormSelect
              name="organization_id"
              label="所属组织"
              rules={[{ required: true, message: '请选择所属组织' }]}
              options={(orgsQuery.data?.items || []).map((o) => ({
                label: `${o.name} (${o.slug})`,
                value: o.id,
              }))}
            />
            <ProFormText name="name" label="项目名称" rules={[{ required: true, min: 2 }]} />
            <ProFormText
              name="key"
              label="项目标识 (Key)"
              placeholder="大写字母/数字，例如 PAY"
              rules={[{ required: true, pattern: /^[A-Za-z0-9_-]{2,40}$/, message: '请输入 2-40 位字母或数字' }]}
            />
            <ProFormTextArea name="description" label="项目描述" />
          </ModalForm>,
        ]}
      />

      <Drawer
        title={selectedProject ? `项目配置：${selectedProject.name} (${selectedProject.key})` : '项目配置'}
        width={780}
        open={selectedProject !== null}
        onClose={() => setSelectedProject(null)}
        destroyOnClose
      >
        {selectedProject ? (
          <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <ProDescriptions column={2} dataSource={selectedProject}>
              <ProDescriptions.Item label="项目名称" dataIndex="name" />
              <ProDescriptions.Item label="项目标识" dataIndex="key" />
              <ProDescriptions.Item label="所属组织 ID" dataIndex="organization_id" />
              <ProDescriptions.Item label="我的角色" dataIndex="my_role" />
              <ProDescriptions.Item label="描述" dataIndex="description" span={2} />
            </ProDescriptions>

            <Tabs
              items={[
                {
                  key: 'members',
                  label: '成员权限',
                  children: (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <ModalForm
                        title="添加项目成员"
                        trigger={<Button size="small" type="primary">添加成员</Button>}
                        modalProps={{ destroyOnClose: true }}
                        onFinish={async (v) => {
                          try {
                            await projectsApi.addMember(selectedProject.id, {
                              user_id: Number(v.user_id),
                              role: v.role as 'owner' | 'tester' | 'viewer',
                            });
                            message.success('成员已添加');
                            void membersQuery.refetch();
                            return true;
                          } catch (err) {
                            message.error(getErrorMessage(err));
                            return false;
                          }
                        }}
                      >
                        <ProFormDigit name="user_id" label="用户 ID（须先属于该组织）" rules={[{ required: true }]} fieldProps={{ precision: 0 }} />
                        <ProFormSelect
                          name="role"
                          label="项目角色"
                          initialValue="tester"
                          options={[
                            { label: '负责人 (owner)', value: 'owner' },
                            { label: '测试工程师 (tester)', value: 'tester' },
                            { label: '只读成员 (viewer)', value: 'viewer' },
                          ]}
                        />
                      </ModalForm>
                      <Table<ProjectMemberOut>
                        rowKey="id"
                        size="small"
                        pagination={false}
                        dataSource={membersQuery.data || []}
                        columns={[
                          { title: '用户 ID', dataIndex: 'user_id', width: 80 },
                          { title: '用户名', dataIndex: 'username' },
                          { title: '角色', dataIndex: 'role', render: (v: string) => <Tag color="blue">{v}</Tag> },
                          {
                            title: '操作',
                            width: 80,
                            render: (_, m) => (
                              <Popconfirm
                                title="移除该成员？"
                                onConfirm={async () => {
                                  await projectsApi.removeMember(selectedProject.id, m.user_id);
                                  message.success('已移除');
                                  void membersQuery.refetch();
                                }}
                              >
                                <a style={{ color: '#ff4d4f' }}>移除</a>
                              </Popconfirm>
                            ),
                          },
                        ]}
                      />
                    </Space>
                  ),
                },
                {
                  key: 'environments',
                  label: '环境管理',
                  children: (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <ModalForm
                        title="新建测试环境"
                        trigger={<Button size="small" type="primary">新建环境</Button>}
                        modalProps={{ destroyOnClose: true }}
                        onFinish={async (v) => {
                          try {
                            await projectsApi.createEnvironment(selectedProject.id, {
                              name: v.name as string,
                              base_url: (v.base_url as string) || '',
                              is_default: Boolean(v.is_default),
                              is_production: Boolean(v.is_production),
                              headers: {},
                              variables: {},
                            });
                            message.success('环境已创建');
                            void envsQuery.refetch();
                            return true;
                          } catch (err) {
                            message.error(getErrorMessage(err));
                            return false;
                          }
                        }}
                      >
                        <ProFormText name="name" label="环境名称" rules={[{ required: true }]} />
                        <ProFormText name="base_url" label="基础地址 (Base URL)" placeholder="https://staging.example.com" />
                        <ProFormSwitch name="is_default" label="设为默认环境" />
                        <ProFormSwitch name="is_production" label="生产环境（禁止写库与主动扫描）" />
                      </ModalForm>
                      <Table<EnvironmentOut>
                        rowKey="id"
                        size="small"
                        pagination={false}
                        dataSource={envsQuery.data || []}
                        columns={[
                          { title: '名称', dataIndex: 'name' },
                          { title: 'Base URL', dataIndex: 'base_url', ellipsis: true },
                          {
                            title: '标记',
                            render: (_, e) => (
                              <Space>
                                {e.is_default ? <Tag color="green">默认</Tag> : null}
                                {e.is_production ? <Tag color="red">生产保护</Tag> : null}
                              </Space>
                            ),
                          },
                          {
                            title: '操作',
                            width: 80,
                            render: (_, e) => (
                              <Popconfirm
                                title="删除该环境？"
                                onConfirm={async () => {
                                  try {
                                    await projectsApi.deleteEnvironment(selectedProject.id, e.id);
                                    message.success('环境已删除');
                                    void envsQuery.refetch();
                                  } catch (err) {
                                    message.error(getErrorMessage(err));
                                  }
                                }}
                              >
                                <a style={{ color: '#ff4d4f' }}>删除</a>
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
                  label: '加密凭据',
                  children: (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <ModalForm
                        title="新建加密凭据（落库 Fernet 加密，永不回显明文）"
                        trigger={<Button size="small" type="primary">新建凭据</Button>}
                        modalProps={{ destroyOnClose: true }}
                        onFinish={async (v) => {
                          try {
                            await projectsApi.createCredential(selectedProject.id, {
                              name: v.name as string,
                              kind: (v.kind as 'api_key') || 'api_key',
                              secret_value: v.secret_value as string,
                              description: (v.description as string) || '',
                            });
                            message.success('凭据已加密保存');
                            void credsQuery.refetch();
                            return true;
                          } catch (err) {
                            message.error(getErrorMessage(err));
                            return false;
                          }
                        }}
                      >
                        <ProFormText name="name" label="凭据名称" rules={[{ required: true }]} />
                        <ProFormSelect
                          name="kind"
                          label="凭据类型"
                          initialValue="api_key"
                          options={[
                            { label: 'API Key', value: 'api_key' },
                            { label: 'Bearer Token', value: 'bearer_token' },
                            { label: 'Basic Auth', value: 'basic_auth' },
                            { label: 'Webhook Secret', value: 'webhook_secret' },
                            { label: '其他', value: 'other' },
                          ]}
                        />
                        <ProFormText.Password name="secret_value" label="密文内容" rules={[{ required: true }]} />
                        <ProFormTextArea name="description" label="用途说明" />
                      </ModalForm>
                      <Table<CredentialOut>
                        rowKey="id"
                        size="small"
                        pagination={false}
                        dataSource={credsQuery.data || []}
                        columns={[
                          { title: '名称', dataIndex: 'name' },
                          { title: '类型', dataIndex: 'kind', render: (v: string) => <Tag>{v}</Tag> },
                          { title: '脱敏摘要', dataIndex: 'masked_value' },
                          {
                            title: '操作',
                            width: 80,
                            render: (_, c) => (
                              <Popconfirm
                                title="删除该凭据？"
                                onConfirm={async () => {
                                  await projectsApi.deleteCredential(selectedProject.id, c.id);
                                  message.success('凭据已删除');
                                  void credsQuery.refetch();
                                }}
                              >
                                <a style={{ color: '#ff4d4f' }}>删除</a>
                              </Popconfirm>
                            ),
                          },
                        ]}
                      />
                    </Space>
                  ),
                },
                {
                  key: 'targets',
                  label: '授权出站目标',
                  children: (
                    <Space direction="vertical" style={{ width: '100%' }}>
                      <ModalForm
                        title="添加授权出站目标"
                        trigger={<Button size="small" type="primary">添加目标</Button>}
                        modalProps={{ destroyOnClose: true }}
                        onFinish={async (v) => {
                          try {
                            await projectsApi.createTarget(selectedProject.id, {
                              scheme: (v.scheme as 'http' | 'https') || 'https',
                              host: v.host as string,
                              port: Number(v.port || 443),
                              allow_active_scan: Boolean(v.allow_active_scan),
                              note: (v.note as string) || '',
                            });
                            message.success('授权目标已添加');
                            void targetsQuery.refetch();
                            return true;
                          } catch (err) {
                            message.error(getErrorMessage(err));
                            return false;
                          }
                        }}
                      >
                        <ProFormSelect name="scheme" label="协议" initialValue="https" options={[{ label: 'https', value: 'https' }, { label: 'http', value: 'http' }]} />
                        <ProFormText name="host" label="主机域名" rules={[{ required: true }]} />
                        <ProFormDigit name="port" label="端口" initialValue={443} fieldProps={{ precision: 0 }} />
                        <ProFormSwitch name="allow_active_scan" label="允许授权主动安全扫描" />
                        <ProFormText name="note" label="备注" />
                      </ModalForm>
                      <Table<AuthorizedTargetOut>
                        rowKey="id"
                        size="small"
                        pagination={false}
                        dataSource={targetsQuery.data || []}
                        columns={[
                          { title: '目标', render: (_, t) => `${t.scheme}://${t.host}:${t.port}` },
                          {
                            title: '主动扫描',
                            dataIndex: 'allow_active_scan',
                            render: (v: boolean) => (v ? <Tag color="orange">已授权</Tag> : <Tag>仅被动/接口</Tag>),
                          },
                          { title: '备注', dataIndex: 'note' },
                          {
                            title: '操作',
                            width: 80,
                            render: (_, t) => (
                              <Popconfirm
                                title="移除该目标？"
                                onConfirm={async () => {
                                  await projectsApi.deleteTarget(selectedProject.id, t.id);
                                  message.success('已移除');
                                  void targetsQuery.refetch();
                                }}
                              >
                                <a style={{ color: '#ff4d4f' }}>移除</a>
                              </Popconfirm>
                            ),
                          },
                        ]}
                      />
                    </Space>
                  ),
                },
              ]}
            />
          </Space>
        ) : null}
      </Drawer>
    </PageShell>
  );
}
