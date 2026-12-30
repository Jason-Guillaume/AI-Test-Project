import { RemoteResourceSelect } from '@/shared/components/RemoteResourceSelect';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { useWorkspace } from './WorkspaceContext';

export function ProjectSelector({ governance = false }: { governance?: boolean }) {
  const { currentProject, setProjectId, loading } = useWorkspace();
  const label = (project: { name: string; key: string }) =>
    governance ? `${project.name} (${project.key})` : project.name;
  return (
    <RemoteResourceSelect
      aria-label={governance ? '选择治理项目' : '当前项目'}
      className="atp-project-selector"
      size={governance ? 'middle' : 'small'}
      loading={loading}
      placeholder="选择当前项目"
      value={currentProject?.id}
      fallbackOption={currentProject && { value: currentProject.id, label: label(currentProject) }}
      onChange={id => setProjectId(Number(id))}
      queryKeyPrefix={['projects', 'selector', governance]}
      fetchPage={async params => {
        const { items, total } = await projectsApi.list(params);
        return { total, items: items.map(p => ({ value: p.id, label: label(p) })) };
      }}
    />
  );
}
