/**
 * 项目成员管理标签页：支持从所属组织成员中添加项目成员、变更角色（owner/tester/viewer）与移除成员。
 */
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Form, Popconfirm, Select, Space, Table } from 'antd';
import { adminSystemApi } from '@/domains/admin-system/api/adminSystemApi';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectMemberOut } from '@/shared/api/types';

type ProjectRole = 'owner' | 'tester' | 'viewer';

const ROLE_OPTIONS: Array<{ value: ProjectRole; label: string }> = [
  { value: 'owner', label: 'Owner（负责人）' },
  { value: 'tester', label: 'Tester（测试成员）' },
  { value: 'viewer', label: 'Viewer（只读成员）' },
];

interface ProjectMembersTabProps {
  projectId: number;
  organizationId: number;
  items: ProjectMemberOut[];
}

export function ProjectMembersTab({ projectId, organizationId, items }: ProjectMembersTabProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm<{ user_id: number; role: ProjectRole }>();

  const orgMembersQuery = useQuery({
    queryKey: queryKeys.organizations.members(organizationId),
    queryFn: () => adminSystemApi.listOrgMembers(organizationId),
    enabled: Boolean(organizationId),
  });

  const existingUserIds = new Set(items.map((m) => m.user_id));
  const candidateOptions = (orgMembersQuery.data ?? [])
    .filter((m) => !existingUserIds.has(m.user_id))
    .map((m) => ({
      value: m.user_id,
      label: `${m.full_name || m.username} (${m.username})`,
    }));

  const addMutation = useMutation({
    mutationFn: (v: { user_id: number; role: ProjectRole }) => projectsApi.addMember(projectId, v),
    onSuccess: () => {
      message.success('项目成员已添加');
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.members(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '添加项目成员失败')),
  });

  const updateRoleMutation = useMutation({
    mutationFn: ({ userId, role }: { userId: number; role: ProjectRole }) =>
      projectsApi.updateMember(projectId, userId, { role }),
    onSuccess: () => {
      message.success('成员角色已更新');
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.members(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '更新角色失败')),
  });

  const removeMutation = useMutation({
    mutationFn: (userId: number) => projectsApi.removeMember(projectId, userId),
    onSuccess: () => {
      message.success('成员已移除');
      void queryClient.invalidateQueries({ queryKey: queryKeys.projects.members(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '移除成员失败')),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={14}>
      <Form form={form} layout="inline" onFinish={(v) => addMutation.mutate(v)}>
        <Form.Item name="user_id" rules={[{ required: true, message: '请选择组织成员' }]}>
          <Select
            showSearch
            optionFilterProp="label"
            placeholder="选择所属组织成员"
            loading={orgMembersQuery.isFetching}
            style={{ width: 220 }}
            options={candidateOptions}
          />
        </Form.Item>
        <Form.Item name="role" initialValue="tester">
          <Select style={{ width: 160 }} options={ROLE_OPTIONS} />
        </Form.Item>
        <Button type="primary" htmlType="submit" icon={<PlusOutlined />} loading={addMutation.isPending}>
          添加成员
        </Button>
      </Form>
      <Table
        scroll={{ x: 700 }}
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={items}
        columns={[
          { title: '用户名', dataIndex: 'username', width: 120 },
          { title: '姓名', dataIndex: 'full_name', width: 110 },
          { title: '邮箱', dataIndex: 'email', ellipsis: true },
          {
            title: '角色',
            dataIndex: 'role',
            width: 155,
            render: (role: ProjectRole, r) => (
              <Select
                size="small"
                style={{ width: 140 }}
                value={role}
                options={ROLE_OPTIONS}
                onChange={(nextRole) => updateRoleMutation.mutate({ userId: r.user_id, role: nextRole })}
              />
            ),
          },
          {
            title: '操作',
            width: 70,
            render: (_, r) => (
              <Popconfirm title={`确认将 ${r.username} 移出该项目？`} onConfirm={() => removeMutation.mutate(r.user_id)}>
                <Button type="text" danger size="small" icon={<DeleteOutlined />} />
              </Popconfirm>
            ),
          },
        ]}
      />
    </Space>
  );
}
