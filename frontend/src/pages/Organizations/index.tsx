/**
 * 组织管理页面：基于 ProTable + ModalForm + Drawer 实现组织 CRUD 与成员 RBAC 管理。
 */
import { PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProDescriptions,
  ProFormDigit,
  ProFormSelect,
  ProFormText,
  ProFormTextArea,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Space, Table, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { organizationsApi, type OrganizationOut, type OrgMemberOut } from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';

export function OrganizationsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [selectedOrg, setSelectedOrg] = useState<OrganizationOut | null>(null);

  const membersQuery = useQuery({
    queryKey: ['organization', selectedOrg?.id, 'members'],
    queryFn: () => organizationsApi.listMembers(selectedOrg!.id),
    enabled: selectedOrg !== null,
  });

  const columns: ProColumns<OrganizationOut>[] = [
    { title: '组织名称', dataIndex: 'name' },
    { title: '标识 (Slug)', dataIndex: 'slug', search: false, render: (v) => <Tag>{v}</Tag> },
    { title: '描述', dataIndex: 'description', search: false, ellipsis: true },
    {
      title: '我的角色',
      dataIndex: 'my_role',
      search: false,
      width: 110,
      render: (v) => <Tag color="blue">{v || '-'}</Tag>,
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
      width: 180,
      render: (_, row) => [
        <a key="detail" onClick={() => setSelectedOrg(row)}>
          详情与成员
        </a>,
        row.my_role === 'owner' ? (
          <Popconfirm
            key="del"
            title="确认删除该组织？"
            onConfirm={async () => {
              try {
                await organizationsApi.remove(row.id);
                message.success('组织已归档删除');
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
    <PageShell title="组织管理" subTitle="一级多租户隔离边界与组织成员角色控制">
      <ProTable<OrganizationOut>
        rowKey="id"
        actionRef={actionRef}
        columns={columns}
        search={{ labelWidth: 'auto' }}
        request={async (params) => {
          const res = await organizationsApi.list({
            page: params.current || 1,
            page_size: params.pageSize || 20,
            keyword: params.name as string | undefined,
          });
          return { data: res.items, total: res.total, success: true };
        }}
        toolBarRender={() => [
          <ModalForm
            key="create"
            title="新建组织"
            trigger={
              <Button type="primary" icon={<PlusOutlined />}>
                新建组织
              </Button>
            }
            modalProps={{ destroyOnClose: true }}
            onFinish={async (values) => {
              try {
                await organizationsApi.create({
                  name: values.name as string,
                  slug: values.slug as string,
                  description: (values.description as string) || '',
                });
                message.success('组织创建成功');
                void actionRef.current?.reload();
                void queryClient.invalidateQueries({ queryKey: ['dashboard'] });
                return true;
              } catch (err) {
                message.error(getErrorMessage(err));
                return false;
              }
            }}
          >
            <ProFormText name="name" label="组织名称" rules={[{ required: true, min: 2 }]} />
            <ProFormText
              name="slug"
              label="组织标识 (Slug)"
              placeholder="小写字母、数字、短横线，例如 qa-core"
              rules={[{ required: true, pattern: /^[a-z0-9-]+$/, message: '仅支持小写字母、数字和短横线' }]}
            />
            <ProFormTextArea name="description" label="描述" />
          </ModalForm>,
        ]}
      />

      <Drawer
        title={selectedOrg ? `组织详情：${selectedOrg.name}` : '组织详情'}
        width={680}
        open={selectedOrg !== null}
        onClose={() => setSelectedOrg(null)}
        destroyOnClose
      >
        {selectedOrg ? (
          <Space direction="vertical" size="large" style={{ width: '100%' }}>
            <ProDescriptions column={2} dataSource={selectedOrg}>
              <ProDescriptions.Item label="组织名称" dataIndex="name" />
              <ProDescriptions.Item label="Slug" dataIndex="slug" />
              <ProDescriptions.Item label="我的角色" dataIndex="my_role" />
              <ProDescriptions.Item label="描述" dataIndex="description" span={2} />
            </ProDescriptions>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong>组织成员</strong>
              {selectedOrg.my_role === 'owner' || selectedOrg.my_role === 'admin' ? (
                <ModalForm
                  title="添加组织成员"
                  trigger={<Button size="small" type="primary">添加成员</Button>}
                  modalProps={{ destroyOnClose: true }}
                  onFinish={async (values) => {
                    try {
                      await organizationsApi.addMember(selectedOrg.id, {
                        user_id: Number(values.user_id),
                        role: values.role as 'owner' | 'admin' | 'member',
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
                  <ProFormDigit name="user_id" label="用户 ID" rules={[{ required: true }]} fieldProps={{ precision: 0 }} />
                  <ProFormSelect
                    name="role"
                    label="组织角色"
                    initialValue="member"
                    options={[
                      { label: '负责人 (owner)', value: 'owner' },
                      { label: '管理员 (admin)', value: 'admin' },
                      { label: '成员 (member)', value: 'member' },
                    ]}
                  />
                </ModalForm>
              ) : null}
            </div>

            <Table<OrgMemberOut>
              rowKey="id"
              size="small"
              loading={membersQuery.isPending}
              pagination={false}
              dataSource={membersQuery.data || []}
              columns={[
                { title: '用户 ID', dataIndex: 'user_id', width: 80 },
                { title: '用户名', dataIndex: 'username' },
                { title: '邮箱', dataIndex: 'email' },
                { title: '角色', dataIndex: 'role', render: (v: string) => <Tag color="blue">{v}</Tag> },
                {
                  title: '操作',
                  width: 90,
                  render: (_, m) => (
                    <Popconfirm
                      title="移除该成员？"
                      onConfirm={async () => {
                        try {
                          await organizationsApi.removeMember(selectedOrg.id, m.user_id);
                          message.success('已移除成员');
                          void membersQuery.refetch();
                        } catch (err) {
                          message.error(getErrorMessage(err));
                        }
                      }}
                    >
                      <a style={{ color: '#ff4d4f' }}>移除</a>
                    </Popconfirm>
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
