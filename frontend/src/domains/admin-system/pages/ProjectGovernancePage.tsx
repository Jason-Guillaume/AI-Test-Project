import { Card, Select } from 'antd';
import { Navigate, useParams } from 'react-router-dom';
import { ProjectConfiguration, projectConfigurationLabels, type ProjectConfigurationSection } from '@/domains/projects/components/ProjectConfiguration';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectGovernancePage() {
  const { section } = useParams<'section'>();
  const { projects, currentProject, loading, projectError, setProjectId, refreshWorkspace } = useWorkspace();
  if (!section || !Object.prototype.hasOwnProperty.call(projectConfigurationLabels, section)) {
    return <Navigate replace to="/admin/projects" />;
  }
  const key = section as ProjectConfigurationSection;

  return (
    <div className="atp-page-shell">
      <PageHeader title={projectConfigurationLabels[key]} extra={<Select
        aria-label="选择治理项目" className="atp-project-selector" placeholder="选择项目"
        loading={loading} showSearch optionFilterProp="label" value={currentProject?.id}
        onChange={setProjectId} options={projects.map((item) => ({ value: item.id, label: `${item.name} (${item.key})` }))}
      />} />
      {projectError ? <ErrorState error={projectError} onRetry={() => void refreshWorkspace()} />
        : loading ? <LoadingState />
        : currentProject ? <Card size="small">
          <ProjectConfiguration key={`${currentProject.id}-${key}`} project={currentProject} section={key} />
        </Card>
        : <ProjectRequiredState />}
    </div>
  );
}
