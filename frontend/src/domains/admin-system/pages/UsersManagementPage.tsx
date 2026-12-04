/**
 * 系统管理后台 - 用户管理页面：支持搜索筛选、创建用户、启停账号、管理员赋权与重置密码。
 */
import { EditOutlined, KeyOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Select, Space, Switch, Table, Tag } from 'antd';
import { useState } from 'react';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { UserOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export function UsersManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [activeFilter, setActiveFilter] = useState<boolean | undefined>(undefined);
  const [createOpen, setCreateOpen] = useState(false);
  const [editingUser, setEditingUser] = useState<UserOut | null>(null);
  const [resetTarget, setResetTarget] = useState<UserOut | null>(null);
  const [form] = Form.useForm();
  const [editForm] = Form.useForm();
  const [pwdForm] = Form.useForm();

  const usersQuery = useQuery({
    queryKey: queryKeys.admin.users({ page, pageSize, keyword, is_active: activeFilter }),
    queryFn: () =>
      adminSystemApi.listUsers({
        page,
        page_size: pageSize,
        keyword: keyword || undefined,
        is_active: activeFilter,
      }),
  });

  const createMutation = useMutation({
    mutationFn: (v: { username: string; email: string; full_name: string; password: string; is_admin?: boolean }) =>
      adminSystemApi.createUser({ ...v, is_admin: Boolean(v.is_admin) }),
    onSuccess: () => {
      message.success('用户已创建');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: ['admin', 'users'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, patch }: { id: number; patch: { is_active?: boolean; is_admin?: boolean; full_name?: string; email?: string } }) =>
      adminSystemApi.updateUser(id, patch),
    onSuccess: () => {
      message.success('用户信息已更新');
      setEditingUser(null);
      editForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: ['admin', 'users'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const resetPwdMutation = useMutation({
    mutationFn: (newPassword: string) => adminSystemApi.resetPassword(resetTarget!.id, newPassword),
    onSuccess: () => {
      message.success('密码已重置');
      setResetTarget(null);
      pwdForm.resetFields();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (usersQuery.isPending) return <LoadingState tip="正在加载用户列表..." />;
  if (usersQuery.isError) return <ErrorState error={usersQuery.error} onRetry={usersQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="用户管理"
        subtitle="全平台账号生命周期管理、状态启停、管理员权限分配与安全重置密码"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            新建用户
          </Button>
        }
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Space wrap>
            <Input.Search
              allowClear
              placeholder="搜索用户名、姓名或邮箱"
              style={{ width: 260 }}
              onSearch={(v) => { setKeyword(v); setPage(1); }}
            />
            <Select
              allowClear
              placeholder="账号状态"
              style={{ width: 120 }}
              value={activeFilter}
              onChange={(v) => { setActiveFilter(v); setPage(1); }}
              options={[{ value: true, label: '已启用' }, { value: false, label: '已禁用' }]}
            />
          </Space>
          <Tag>共 {usersQuery.data.total} 名用户</Tag>
        </div>

        <Table
          size="small"
          rowKey="id"
          loading={usersQuery.isFetching}
          dataSource={usersQuery.data.items}
          pagination={{
            current: page,
            pageSize,
            total: usersQuery.data.total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 名用户`,
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            },
          }}
          columns={[
            { title: '用户名', dataIndex: 'username', width: 140 },
            { title: '姓名', dataIndex: 'full_name', width: 130 },
            { title: '邮箱', dataIndex: 'email', ellipsis: true },
            {
              title: '角色',
              dataIndex: 'is_admin',
              width: 110,
              render: (v: boolean, r) => (
                <Switch
                  size="small"
                  checked={v}
                  checkedChildren="管理员"
                  unCheckedChildren="成员"
                  onChange={(checked) => updateMutation.mutate({ id: r.id, patch: { is_admin: checked } })}
                />
              ),
            },
            {
              title: '状态',
              dataIndex: 'is_active',
              width: 90,
              render: (v: boolean, r) => (
                <Switch
                  size="small"
                  checked={v}
                  onChange={(checked) => updateMutation.mutate({ id: r.id, patch: { is_active: checked } })}
                />
              ),
            },
            { title: '最近登录', dataIndex: 'last_login_at', width: 160, render: (v: string | null) => formatDateTime(v) },
            {
              title: '操作',
              width: 170,
              render: (_, r) => (
                <Space size={4}>
                  <Button
                    size="small"
                    type="link"
                    icon={<EditOutlined />}
                    onClick={() => {
                      setEditingUser(r);
                      editForm.setFieldsValue({ full_name: r.full_name, email: r.email });
                    }}
                  >
                    编辑
                  </Button>
                  <Button size="small" type="link" icon={<KeyOutlined />} onClick={() => setResetTarget(r)}>
                    重置密码
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建平台用户"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="email" label="邮箱" rules={[{ required: true, type: 'email', message: '请输入有效邮箱' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="full_name" label="姓名" rules={[{ required: true, message: '请输入姓名' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="password" label="初始密码" rules={[{ required: true, min: 8, message: '密码至少 8 位' }]}>
            <Input.Password />
          </Form.Item>
          <Form.Item name="is_admin" label="设为系统管理员" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={editingUser ? `编辑用户 · ${editingUser.username}` : '编辑用户'}
        open={Boolean(editingUser)}
        onCancel={() => setEditingUser(null)}
        onOk={() => editForm.submit()}
        confirmLoading={updateMutation.isPending}
        destroyOnHidden
      >
        <Form
          form={editForm}
          layout="vertical"
          onFinish={(v: { full_name: string; email: string }) =>
            editingUser && updateMutation.mutate({ id: editingUser.id, patch: v })
          }
        >
          <Form.Item name="full_name" label="姓名" rules={[{ required: true, message: '请输入姓名' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="email" label="邮箱" rules={[{ required: true, type: 'email', message: '请输入有效邮箱' }]}>
            <Input />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={resetTarget ? `重置密码 · ${resetTarget.username}` : '重置密码'}
        open={Boolean(resetTarget)}
        onCancel={() => setResetTarget(null)}
        onOk={() => pwdForm.submit()}
        confirmLoading={resetPwdMutation.isPending}
        destroyOnHidden
      >
        <Form form={pwdForm} layout="vertical" onFinish={(v: { new_password: string }) => resetPwdMutation.mutate(v.new_password)}>
          <Form.Item name="new_password" label="新密码" rules={[{ required: true, min: 8, message: '密码至少 8 位' }]}>
            <Input.Password placeholder="输入至少 8 位新密码" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
