import { Drawer, Tabs } from 'antd';
import type { ProjectOut } from '@/shared/api/types';
import { ProjectConfiguration, projectConfigurationLabels, type ProjectConfigurationSection } from './ProjectConfiguration';

export function ProjectConfigDrawer({ project, onClose }: { project: ProjectOut | null; onClose: () => void }) {
  return (
    <Drawer
      title={project ? `项目配置 · ${project.name} (${project.key})` : '项目配置'}
      open={Boolean(project)}
      onClose={onClose}
      width="min(720px, 100vw)"
    >
      {project && <Tabs key={project.id} destroyOnHidden items={Object.entries(projectConfigurationLabels).map(([section, label]) => ({
        key: section,
        label,
        children: <ProjectConfiguration project={project} section={section as ProjectConfigurationSection} />,
      }))} />}
    </Drawer>
  );
}
