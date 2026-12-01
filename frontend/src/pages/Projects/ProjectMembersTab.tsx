/**
 * 项目详情抽屉：成员权限管理标签页。
 */
import { ModalForm, ProFormDigit, ProFormSelect } from '@ant-design/pro-components';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tag } from 'antd';
import { getErrorMessage } from '@/api/client';
import { projectsApi, type ProjectMemberOut } from '@/api/endpoints';

interface Props {
  projectId: number;
}

export function ProjectMembersTab({ projectId }: Props) {
  const { message } = App.useApp();
  const membersQuery = useQuery({
    queryKey: ['project', projectId, 'members'],
    queryFn: () => projectsApi.listMembers(projectId),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <ModalForm
        title="添加项目成员"
        trigger={
          <Button size="small" type="primary">
            添加成员
          </Button>
        }
        modalProps={{ destroyOnClose: true }}
        onFinish={async (v) => {
          try {
            await projectsApi.addMember(projectId, {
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
        <ProFormDigit
          name="user_id"
          label="用户 ID（须先属于该组织）"
          rules={[{ required: true }]}
          fieldProps={{ precision: 0 }}
        />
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
        loading={membersQuery.isLoading}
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
                  try {
                    await projectsApi.removeMember(projectId, m.user_id);
                    message.success('已移除');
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
  );
}
