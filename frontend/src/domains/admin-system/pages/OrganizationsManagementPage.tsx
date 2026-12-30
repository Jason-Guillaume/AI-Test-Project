import { RowActions } from '@/shared/components/RowActions';
/**
 * 系统管理后台 - 组织管理页面：组织列表、新建/删除与组织成员管理抽屉（支持直接新建成员账号并加入组织）。
 */
import { EditOutlined, PlusOutlined, TeamOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Popconfirm, Table, Tag, Grid } from 'antd';
import { useState } from 'react';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { OrgMembersDrawer } from '@/domains/admin-system/components/OrgMembersDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { OrganizationOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export function OrganizationsManagementPage() {
  const compact = Grid.useBreakpoint().md === false;
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [editingOrg, setEditingOrg] = useState<OrganizationOut | null>(null);
  const [activeOrg, setActiveOrg] = useState<OrganizationOut | null>(null);
  const [form] = Form.useForm();
  const [editForm] = Form.useForm();

  const orgsQuery = useQuery({
    queryKey: queryKeys.organizations.list({ page, pageSize, keyword }),
    queryFn: () => adminSystemApi.listOrganizations({ page, page_size: pageSize, keyword: keyword || undefined }),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { name: string; description?: string } }) =>
      adminSystemApi.updateOrganization(id, body),
    onSuccess: () => {
      message.success('组织信息已更新');
      setEditingOrg(null);
      editForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.organizations.all });
    },
    onError: (e) => message.error(getErrorMessage(e)),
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

  if (orgsQuery.isPending) return <LoadingState tip="正在加载组织列表..." />;
  if (orgsQuery.isError) return <ErrorState error={orgsQuery.error} onRetry={orgsQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="组织管理"
        subtitle="管理多租户组织边界、直接新增组织成员账号与组织级角色授权"
        extra={
          <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
            新建组织
          </Button>
        }
      />

      <Card size="small">
        <div className="atp-toolbar">
          <Input.Search
            allowClear
            placeholder="搜索组织名称或 Slug"
            style={{ width: 260 }}
            onSearch={(v) => { setKeyword(v); setPage(1); }}
          />
          <Tag>共 {orgsQuery.data.total} 个组织</Tag>
        </div>

        <Table
          scroll={{ x: 900 }}
          size="small"
          rowKey="id"
          loading={orgsQuery.isFetching}
          dataSource={orgsQuery.data.items}
          pagination={{
            current: page,
            pageSize,
            total: orgsQuery.data.total,
            showSizeChanger: true,
            showTotal: (t) => `共 ${t} 个组织`,
            onChange: (nextPage, nextSize) => {
              setPage(nextSize !== pageSize ? 1 : nextPage);
              setPageSize(nextSize);
            },
          }}
          columns={[
            { title: '组织名称', dataIndex: 'name' },
            { title: 'Slug', dataIndex: 'slug', width: 150, render: (v: string) => <Tag>{v}</Tag> },
            { title: '描述', dataIndex: 'description', ellipsis: true },
            { title: '创建时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              fixed: 'right',
              width: compact ? 76 : 220,
              render: (_, r) => (
                <RowActions name={r.name}>
                  <Button
                    size="small"
                    type="link"
                    icon={<EditOutlined />}
                    onClick={() => {
                      setEditingOrg(r);
                      editForm.setFieldsValue({ name: r.name, description: r.description });
                    }}
                  >
                    编辑
                  </Button>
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
                </RowActions>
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
        destroyOnHidden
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

      <Modal
        title={editingOrg ? `编辑组织 · ${editingOrg.name}` : '编辑组织'}
        open={Boolean(editingOrg)}
        onCancel={() => setEditingOrg(null)}
        onOk={() => editForm.submit()}
        confirmLoading={updateMutation.isPending}
        destroyOnHidden
      >
        <Form
          form={editForm}
          layout="vertical"
          onFinish={(v: { name: string; description?: string }) =>
            editingOrg && updateMutation.mutate({ id: editingOrg.id, body: v })
          }
        >
          <Form.Item name="name" label="组织名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="description" label="描述">
            <Input.TextArea rows={2} />
          </Form.Item>
        </Form>
      </Modal>

      <OrgMembersDrawer organization={activeOrg} onClose={() => setActiveOrg(null)} />
    </div>
  );
}
