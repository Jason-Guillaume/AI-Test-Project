/**
 * 系统管理后台 - 组织管理页面：组织列表、新建/删除与成员角色管理抽屉。
 */
import { PlusOutlined, TeamOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Form, Input, InputNumber, Modal, Popconfirm, Select, Space, Table, Tag } from 'antd';
import { useState } from 'react';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { OrganizationOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export function OrganizationsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [keyword, setKeyword] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [activeOrg, setActiveOrg] = useState<OrganizationOut | null>(null);
  const [form] = Form.useForm();
  const [memberForm] = Form.useForm();

  const orgsQuery = useQuery({
    queryKey: queryKeys.organizations.list({ keyword }),
    queryFn: () => adminSystemApi.listOrganizations({ page: 1, page_size: 100, keyword: keyword || undefined }),
  });

  const membersQuery = useQuery({
    queryKey: queryKeys.organizations.members(activeOrg?.id ?? 0),
    queryFn: () => adminSystemApi.listOrgMembers(activeOrg!.id),
    enabled: Boolean(activeOrg),
  });

  const createMutation = useMutation({
    mutationFn: (v: { name: string; slug: string; description?: string }) =>
      adminSystemApi.createOrganization({ ...v, description: v.description ?? '' }),
    onSuccess: () => {
      message.success('组织已创建');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.all });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const addMemberMutation = useMutation({
    mutationFn: (v: { user_id: number; role: 'owner' | 'admin' | 'member' }) =>
      adminSystemApi.addOrgMember(activeOrg!.id, v),
    onSuccess: () => {
      message.success('组织成员已添加');
      memberForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.members(activeOrg!.id) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (orgsQuery.isPending) return <LoadingState tip="正在加载组织列表..." />;
  if (orgsQuery.isError) return <ErrorState error={orgsQuery.error} onRetry={orgsQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="组织管理"
        subtitle="管理多租户组织边界、成员归属与组织级角色授权"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            新建组织
          </Button>
        }
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Input.Search allowClear placeholder="搜索组织名称或 Slug" style={{ width: 260 }} onSearch={setKeyword} />
          <Tag>共 {orgsQuery.data.total} 个组织</Tag>
        </div>

        <Table
          size="small"
          rowKey="id"
          loading={orgsQuery.isFetching}
          dataSource={orgsQuery.data.items}
          columns={[
            { title: '组织名称', dataIndex: 'name' },
            { title: 'Slug', dataIndex: 'slug', width: 150, render: (v: string) => <Tag>{v}</Tag> },
            { title: '描述', dataIndex: 'description', ellipsis: true },
            { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              width: 170,
              render: (_, r) => (
                <Space size={4}>
                  <Button size="small" type="link" icon={<TeamOutlined />} onClick={() => setActiveOrg(r)}>
                    成员管理
                  </Button>
                  <Popconfirm
                    title="确认删除该组织？"
                    onConfirm={() =>
                      void adminSystemApi
                        .deleteOrganization(r.id)
                        .then(() => {
                          message.success('组织已删除');
                          void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.all });
                        })
                        .catch((e) => message.error(getErrorMessage(e)))
                    }
                  >
                    <Button size="small" type="link" danger>
                      删除
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Modal
        title="新建组织"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="name" label="组织名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：基础质量效能部" />
          </Form.Item>
          <Form.Item name="slug" label="唯一标识 (Slug)" rules={[{ required: true, message: '请输入 Slug' }]}>
            <Input placeholder="例如：qa-platform" />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <Drawer
        title={activeOrg ? `组织成员 · ${activeOrg.name}` : '组织成员'}
        open={Boolean(activeOrg)}
        onClose={() => setActiveOrg(null)}
        width={620}
      >
        <Space direction="vertical" style={{ width: '100%' }} size={14}>
          <Form form={memberForm} layout="inline" onFinish={(v) => addMemberMutation.mutate(v)}>
            <Form.Item name="user_id" rules={[{ required: true, message: '用户 ID' }]}>
              <InputNumber min={1} placeholder="用户 ID" style={{ width: 120 }} />
            </Form.Item>
            <Form.Item name="role" initialValue="member">
              <Select style={{ width: 120 }} options={[{ value: 'owner', label: 'Owner' }, { value: 'admin', label: 'Admin' }, { value: 'member', label: 'Member' }]} />
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={addMemberMutation.isPending}>
              添加成员
            </Button>
          </Form>
          <Table
            size="small"
            rowKey="id"
            pagination={false}
            loading={membersQuery.isFetching}
            dataSource={membersQuery.data ?? []}
            columns={[
              { title: '用户名', dataIndex: 'username' },
              { title: '姓名', dataIndex: 'full_name' },
              { title: '角色', dataIndex: 'role', width: 95, render: (v: string) => <Tag color="blue">{v}</Tag> },
              {
                title: '操作',
                width: 80,
                render: (_, r) => (
                  <Button
                    size="small"
                    type="link"
                    danger
                    onClick={() =>
                      void adminSystemApi.removeOrgMember(activeOrg!.id, r.user_id).then(() => {
                        message.success('成员已移除');
                        void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.members(activeOrg!.id) });
                      })
                    }
                  >
                    移除
                  </Button>
                ),
              },
            ]}
          />
        </Space>
      </Drawer>
    </div>
  );
}
