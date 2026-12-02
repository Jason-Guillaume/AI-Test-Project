/**
 * 项目设置页（/workspace/settings）：
 * 面向受权项目维护者（owner）开放本项目成员、环境、凭据与授权目标治理，复用 ProjectConfiguration。
 */
import { Card, Tabs } from 'antd';
import { useState } from 'react';
import {
  ProjectConfiguration,
  projectConfigurationLabels,
  type ProjectConfigurationSection,
} from '../components/ProjectConfiguration';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function ProjectSettingsPage() {
  const { currentProject } = useWorkspace();
  const [section, setSection] = useState<ProjectConfigurationSection>('members');

  if (!currentProject) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目设置"
        subtitle={`项目：${currentProject.name} · 管理本项目成员、环境、加密凭据与授权目标`}
      />
      <Card size="small">
        <Tabs
          activeKey={section}
          onChange={(key) => setSection(key as ProjectConfigurationSection)}
          items={(Object.keys(projectConfigurationLabels) as ProjectConfigurationSection[]).map((key) => ({
            key,
            label: projectConfigurationLabels[key],
          }))}
        />
        <ProjectConfiguration project={currentProject} section={section} />
      </Card>
    </div>
  );
}
