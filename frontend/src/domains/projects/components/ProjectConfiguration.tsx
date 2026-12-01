import { useQuery } from '@tanstack/react-query';
import { projectsApi } from '../api/projectsApi';
import { ProjectCredentialsTab } from './ProjectCredentialsTab';
import { ProjectEnvironmentsTab } from './ProjectEnvironmentsTab';
import { ProjectMembersTab } from './ProjectMembersTab';
import { ProjectTargetsTab } from './ProjectTargetsTab';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ProjectOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';

export const projectConfigurationLabels = {
  members: '项目成员',
  environments: '环境配置',
  credentials: '凭据管理',
  targets: '授权目标',
} as const;

export type ProjectConfigurationSection = keyof typeof projectConfigurationLabels;

export function ProjectConfiguration({ project, section }: {
  project: ProjectOut;
  section: ProjectConfigurationSection;
}) {
  const { id, organization_id } = project;
  const members = useQuery({
    queryKey: queryKeys.projects.members(id), queryFn: () => projectsApi.listMembers(id),
    enabled: section === 'members',
  });
  const environments = useQuery({
    queryKey: queryKeys.projects.environments(id), queryFn: () => projectsApi.listEnvironments(id),
    enabled: section === 'environments',
  });
  const credentials = useQuery({
    queryKey: queryKeys.projects.credentials(id), queryFn: () => projectsApi.listCredentials(id),
    enabled: section === 'credentials',
  });
  const targets = useQuery({
    queryKey: queryKeys.projects.targets(id), queryFn: () => projectsApi.listTargets(id),
    enabled: section === 'targets',
  });
  const query = { members, environments, credentials, targets }[section];

  if (query.isPending) return <LoadingState />;
  if (query.isError) return <ErrorState error={query.error} onRetry={query.refetch} />;
  if (section === 'members') return <ProjectMembersTab projectId={id} organizationId={organization_id} items={members.data ?? []} />;
  if (section === 'environments') return <ProjectEnvironmentsTab projectId={id} items={environments.data ?? []} />;
  if (section === 'credentials') return <ProjectCredentialsTab projectId={id} items={credentials.data ?? []} />;
  return <ProjectTargetsTab projectId={id} items={targets.data ?? []} />;
}
