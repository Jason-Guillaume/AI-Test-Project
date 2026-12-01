/**
 * 项目配置抽屉：集中管理单个项目的环境配置、加密凭据、授权出站目标与项目成员。
 */
import { useQuery } from '@tanstack/react-query';
import { Drawer, Table, Tabs, Tag } from 'antd';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { ProjectCredentialsTab } from '@/domains/projects/components/ProjectCredentialsTab';
import { ProjectEnvironmentsTab } from '@/domains/projects/components/ProjectEnvironmentsTab';
import { ProjectTargetsTab } from '@/domains/projects/components/ProjectTargetsTab';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectOut } from '@/shared/api/types';

export function ProjectConfigDrawer({
  project,
  onClose,
}: {
  project: ProjectOut | null;
  onClose: () => void;
}) {
  const projectId = project?.id ?? 0;

  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId),
    queryFn: () => projectsApi.listEnvironments(projectId),
    enabled: Boolean(project),
  });
  const credsQuery = useQuery({
    queryKey: queryKeys.projects.credentials(projectId),
    queryFn: () => projectsApi.listCredentials(projectId),
    enabled: Boolean(project),
  });
  const targetsQuery = useQuery({
    queryKey: queryKeys.projects.targets(projectId),
    queryFn: () => projectsApi.listTargets(projectId),
    enabled: Boolean(project),
  });
  const membersQuery = useQuery({
    queryKey: queryKeys.projects.members(projectId),
    queryFn: () => projectsApi.listMembers(projectId),
    enabled: Boolean(project),
  });

  return (
    <Drawer
      title={project ? `项目配置 · ${project.name} (${project.key})` : '项目配置'}
      open={Boolean(project)}
      onClose={onClose}
      width={720}
      destroyOnClose
    >
      <Tabs
        items={[
          {
            key: 'environments',
            label: `环境 (${envsQuery.data?.length ?? 0})`,
            children: <ProjectEnvironmentsTab projectId={projectId} items={envsQuery.data ?? []} />,
          },
          {
            key: 'credentials',
            label: `加密凭据 (${credsQuery.data?.length ?? 0})`,
            children: <ProjectCredentialsTab projectId={projectId} items={credsQuery.data ?? []} />,
          },
          {
            key: 'targets',
            label: `授权目标 (${targetsQuery.data?.length ?? 0})`,
            children: <ProjectTargetsTab projectId={projectId} items={targetsQuery.data ?? []} />,
          },
          {
            key: 'members',
            label: `成员 (${membersQuery.data?.length ?? 0})`,
            children: (
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={membersQuery.data ?? []}
                columns={[
                  { title: '用户名', dataIndex: 'username' },
                  { title: '姓名', dataIndex: 'full_name' },
                  { title: '邮箱', dataIndex: 'email' },
                  { title: '角色', dataIndex: 'role', width: 100, render: (v: string) => <Tag color="blue">{v}</Tag> },
                ]}
              />
            ),
          },
        ]}
      />
    </Drawer>
  );
}
