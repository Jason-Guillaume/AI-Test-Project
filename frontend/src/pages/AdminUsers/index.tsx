/**
 * 用户管理页面（仅平台管理员可见，后端与前端路由双重鉴权）。
 */
import { PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProFormSwitch,
  ProFormText,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { App, Button, Switch, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef } from 'react';
import { getErrorMessage } from '@/api/client';
import { usersApi, type UserOut } from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';

export function AdminUsersPage() {
  const { message } = App.useApp();
  const actionRef = useRef<ActionType | undefined>(undefined);

  const columns: ProColumns<UserOut>[] = [
    { title: 'ID', dataIndex: 'id', search: false, width: 70 },
    { title: '用户名', dataIndex: 'username' },
    { title: '邮箱', dataIndex: 'email', search: false },
    { title: '姓名', dataIndex: 'full_name', search: false },
    {
      title: '管理员',
      dataIndex: 'is_admin',
      search: false,
      width: 90,
      render: (_, row) => (row.is_admin ? <Tag color="blue">是</Tag> : <Tag>否</Tag>),
    },
    {
      title: '状态',
      dataIndex: 'is_active',
      search: false,
      width: 100,
      render: (_, row) => (
        <Switch
          checked={row.is_active}
          checkedChildren="启用"
          unCheckedChildren="停用"
          onChange={async (checked) => {
            try {
              await usersApi.update(row.id, { is_active: checked });
              message.success(checked ? '已启用用户' : '已停用用户并失效令牌');
              void actionRef.current?.reload();
            } catch (err) {
              message.error(getErrorMessage(err));
            }
          }}
        />
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      search: false,
      width: 180,
      render: (_, row) => dayjs(row.created_at).format('YYYY-MM-DD HH:mm:ss'),
    },
  ];

  return (
    <PageShell title="用户管理" subTitle="平台管理员账号治理与启停控制">
      <ProTable<UserOut>
        rowKey="id"
        actionRef={actionRef}
        columns={columns}
        search={{ labelWidth: 'auto' }}
        request={async (params) => {
          const res = await usersApi.list({
            page: params.current || 1,
            page_size: params.pageSize || 20,
            keyword: params.username as string | undefined,
          });
          return { data: res.items, total: res.total, success: true };
        }}
        toolBarRender={() => [
          <ModalForm
            key="create"
            title="新建用户"
            trigger={
              <Button type="primary" icon={<PlusOutlined />}>
                新建用户
              </Button>
            }
            modalProps={{ destroyOnClose: true }}
            onFinish={async (v) => {
              try {
                await usersApi.create({
                  username: v.username as string,
                  email: v.email as string,
                  full_name: (v.full_name as string) || '',
                  password: v.password as string,
                  is_admin: Boolean(v.is_admin),
                });
                message.success('用户创建成功');
                void actionRef.current?.reload();
                return true;
              } catch (err) {
                message.error(getErrorMessage(err));
                return false;
              }
            }}
          >
            <ProFormText name="username" label="用户名" rules={[{ required: true, min: 3 }]} />
            <ProFormText name="email" label="邮箱" rules={[{ required: true, type: 'email' }]} />
            <ProFormText name="full_name" label="姓名" />
            <ProFormText.Password name="password" label="初始密码" rules={[{ required: true, min: 8 }]} />
            <ProFormSwitch name="is_admin" label="授予平台管理员权限" />
          </ModalForm>,
        ]}
      />
    </PageShell>
  );
}
