/**
 * 系统管理后台 - 组织成员管理抽屉：
 * 支持直接新建账号并加入组织、从已有平台用户下拉添加成员、在线调整角色与移除成员。
 */
import { DeleteOutlined, PlusOutlined, UserAddOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Form, Input, Popconfirm, Select, Space, Table, Tabs } from 'antd';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { OrganizationOut } from '@/shared/api/types';
import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';

type OrgRole = 'owner' | 'admin' | 'member';

const ORG_ROLE_OPTIONS: Array<{ value: OrgRole; label: string }> = [
  { value: 'owner', label: 'Owner（负责人）' },
  { value: 'admin', label: 'Admin（管理员）' },
  { value: 'member', label: 'Member（普通成员）' },
];

interface CreateAndAddFormValues {
  username: string;
  email: string;
  full_name: string;
  password: string;
  role: OrgRole;
}

export function OrgMembersDrawer({
  organization,
  onClose,
}: {
  organization: OrganizationOut | null;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const orgId = organization?.id ?? 0;
  const [selectForm] = Form.useForm<{ user_id: number; role: OrgRole }>();
  const [createForm] = Form.useForm<CreateAndAddFormValues>();

  const membersQuery = useQuery({
    queryKey: queryKeys.organizations.members(orgId),
    queryFn: () => adminSystemApi.listOrgMembers(orgId),
    enabled: Boolean(organization),
  });

  const existingUserIds = new Set((membersQuery.data ?? []).map((m) => m.user_id));

  const refreshMembers = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.members(orgId) });
    void queryClient.invalidateQueries({ queryKey: ['admin', 'users'] });
  };

  const addExistingMutation = useMutation({
    mutationFn: (v: { user_id: number; role: OrgRole }) => adminSystemApi.addOrgMember(orgId, v),
    onSuccess: () => {
      message.success('组织成员已添加');
      selectForm.resetFields();
      refreshMembers();
    },
    onError: (e) => message.error(getErrorMessage(e, '添加组织成员失败')),
  });

  const createAndAddMutation = useMutation({
    mutationFn: async (v: CreateAndAddFormValues) => {
      const created = await adminSystemApi.createUser({
        username: v.username.trim(),
        email: v.email.trim(),
        full_name: v.full_name.trim() || v.username.trim(),
        password: v.password,
        is_admin: false,
      });
      return adminSystemApi.addOrgMember(orgId, { user_id: created.id, role: v.role });
    },
    onSuccess: () => {
      message.success('新成员账号已创建并加入该组织');
      createForm.resetFields();
      refreshMembers();
    },
    onError: (e) => message.error(getErrorMessage(e, '新增组织成员失败')),
  });

  const updateRoleMutation = useMutation({
    mutationFn: ({ userId, role }: { userId: number; role: OrgRole }) =>
      adminSystemApi.updateOrgMember(orgId, userId, { role }),
    onSuccess: () => {
      message.success('组织成员角色已更新');
      void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.members(orgId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '更新角色失败')),
  });

  const removeMutation = useMutation({
    mutationFn: (userId: number) => adminSystemApi.removeOrgMember(orgId, userId),
    onSuccess: () => {
      message.success('成员已移除');
      void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.members(orgId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '移除成员失败')),
  });

  return (
    <Drawer
      title={organization ? `组织成员管理 · ${organization.name}` : '组织成员管理'}
      open={Boolean(organization)}
      onClose={onClose}
      width={700}
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: '100%' }} size={16}>
        <Tabs
          size="small"
          items={[
            {
              key: 'create',
              label: '直接新建成员账号',
              children: (
                <Form
                  form={createForm}
                  layout="vertical"
                  initialValues={{ role: 'member' }}
                  onFinish={(v) => createAndAddMutation.mutate(v)}
                >
                  <Space wrap style={{ width: '100%' }} size={12}>
                    <Form.Item name="username" label="用户名" rules={[{ required: true, min: 3, message: '至少 3 位字符' }]} style={{ width: 190, marginBottom: 10 }}>
                      <Input placeholder="英文/数字用户名" />
                    </Form.Item>
                    <Form.Item name="email" label="邮箱" rules={[{ required: true, type: 'email', message: '请输入有效邮箱' }]} style={{ width: 220, marginBottom: 10 }}>
                      <Input placeholder="name@company.com" />
                    </Form.Item>
                    <Form.Item name="full_name" label="姓名" rules={[{ required: true, message: '请输入姓名' }]} style={{ width: 170, marginBottom: 10 }}>
                      <Input placeholder="成员姓名" />
                    </Form.Item>
                    <Form.Item name="password" label="初始密码" rules={[{ required: true, min: 8, message: '密码至少 8 位' }]} style={{ width: 200, marginBottom: 10 }}>
                      <Input.Password placeholder="至少 8 位初始密码" />
                    </Form.Item>
                    <Form.Item name="role" label="组织角色" style={{ width: 180, marginBottom: 10 }}>
                      <Select options={ORG_ROLE_OPTIONS} />
                    </Form.Item>
                    <Form.Item label=" " style={{ marginBottom: 10 }}>
                      <Button type="primary" htmlType="submit" icon={<UserAddOutlined />} loading={createAndAddMutation.isPending}>
                        新建并加入组织
                      </Button>
                    </Form.Item>
                  </Space>
                </Form>
              ),
            },
            {
              key: 'existing',
              label: '添加已有平台用户',
              children: (
                <Form form={selectForm} layout="inline" onFinish={(v) => addExistingMutation.mutate(v)}>
                  <Form.Item name="user_id" rules={[{ required: true, message: '请选择已有用户' }]}>
                    <RemoteResourceSelect
                      placeholder="远程搜索并选择已有平台用户"
                      style={{ width: 320 }}
                      queryKeyPrefix={['admin', 'org-member-user-picker', orgId]}
                      fetchPage={async ({ page, page_size, keyword }) => {
                        const res = await adminSystemApi.listUsers({ page, page_size, keyword, is_active: true });
                        return {
                          total: res.total,
                          items: res.items
                            .filter((u) => !existingUserIds.has(u.id))
                            .map((u) => ({ value: u.id, label: `${u.full_name || u.username} (${u.username} · ${u.email})` })),
                        };
                      }}
                    />
                  </Form.Item>
                  <Form.Item name="role" initialValue="member">
                    <Select style={{ width: 165 }} options={ORG_ROLE_OPTIONS} />
                  </Form.Item>
                  <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={addExistingMutation.isPending}>
                    加入组织
                  </Button>
                </Form>
              ),
            },
          ]}
        />

        <Table
          size="small"
          rowKey="id"
          pagination={false}
          loading={membersQuery.isFetching}
          dataSource={membersQuery.data ?? []}
          columns={[
            { title: '用户名', dataIndex: 'username', width: 120 },
            { title: '姓名', dataIndex: 'full_name', width: 110 },
            { title: '邮箱', dataIndex: 'email', ellipsis: true },
            {
              title: '组织角色',
              dataIndex: 'role',
              width: 155,
              render: (role: OrgRole, r) => (
                <Select
                  size="small"
                  style={{ width: 145 }}
                  value={role}
                  options={ORG_ROLE_OPTIONS}
                  onChange={(nextRole) => updateRoleMutation.mutate({ userId: r.user_id, role: nextRole })}
                />
              ),
            },
            {
              title: '操作',
              width: 70,
              render: (_, r) => (
                <Popconfirm
                  title={`确认将 ${r.username} 移出该组织？`}
                  onConfirm={() => removeMutation.mutate(r.user_id)}
                >
                  <Button type="text" danger size="small" icon={<DeleteOutlined />} />
                </Popconfirm>
              ),
            },
          ]}
        />
      </Space>
    </Drawer>
  );
}
