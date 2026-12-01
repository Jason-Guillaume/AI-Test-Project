/**
 * 项目管理页面：项目 CRUD、归档/恢复，及项目详情抽屉入口。
 */
import { PlusOutlined } from '@ant-design/icons';
import {
  ModalForm,
  ProDescriptions,
  ProFormSelect,
  ProFormText,
  ProFormTextArea,
  ProTable,
  type ActionType,
  type ProColumns,
} from '@ant-design/pro-components';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Drawer, Popconfirm, Space, Tabs, Tag } from 'antd';
import dayjs from 'dayjs';
import { useRef, useState } from 'react';
import { getErrorMessage } from '@/api/client';
import { organizationsApi, projectsApi, type ProjectOut } from '@/api/endpoints';
import { PageShell } from '@/components/PageShell';
import { ProjectCredentialsTab } from '@/pages/Projects/ProjectCredentialsTab';
import { ProjectEnvironmentsTab } from '@/pages/Projects/ProjectEnvironmentsTab';
import { ProjectMembersTab } from '@/pages/Projects/ProjectMembersTab';
import { ProjectTargetsTab } from '@/pages/Projects/ProjectTargetsTab';

export function ProjectsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const actionRef = useRef<ActionType | undefined>(undefined);
  const [selectedProject, setSelectedProject] = useState<ProjectOut | null>(null);

  const orgsQuery = useQuery({
    queryKey: ['organizations', 'all-for-select'],
    queryFn: () => organizationsApi.list({ page: 1, page_size: 100 }),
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
                { key: 'members', label: '成员权限', children: <ProjectMembersTab projectId={selectedProject.id} /> },
                { key: 'environments', label: '环境管理', children: <ProjectEnvironmentsTab projectId={selectedProject.id} /> },
                { key: 'credentials', label: '加密凭据', children: <ProjectCredentialsTab projectId={selectedProject.id} /> },
                { key: 'targets', label: '授权出站目标', children: <ProjectTargetsTab projectId={selectedProject.id} /> },
              ]}
            />
          </Space>
        ) : null}
      </Drawer>
    </PageShell>
  );
}
