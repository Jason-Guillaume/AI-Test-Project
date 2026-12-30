import { ProjectSelector } from '@/shared/workspace/ProjectSelector';
import { Card } from 'antd';
import { Navigate, useParams } from 'react-router-dom';
import { ProjectConfiguration, projectConfigurationLabels, type ProjectConfigurationSection } from '@/domains/projects/components/ProjectConfiguration';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectGovernancePage() {
  const { section } = useParams<'section'>();
  const { currentProject, loading, projectError, refreshWorkspace } = useWorkspace();
  if (!section || !Object.prototype.hasOwnProperty.call(projectConfigurationLabels, section)) {
    return <Navigate replace to="/admin/projects" />;
  }
  const key = section as ProjectConfigurationSection;

  return (
    <div className="atp-page-shell">
      <PageHeader title={projectConfigurationLabels[key]} extra={<ProjectSelector governance />} />
      {projectError ? <ErrorState error={projectError} onRetry={() => void refreshWorkspace()} />
        : loading ? <LoadingState />
        : currentProject ? <Card size="small">
          <ProjectConfiguration key={`${currentProject.id}-${key}`} project={currentProject} section={key} />
        </Card>
        : <ProjectRequiredState />}
    </div>
  );
}
