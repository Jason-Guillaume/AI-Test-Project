/**
 * 项目设置页（/workspace/settings）：
 * 面向受权项目维护者（owner）开放本项目成员、环境、凭据、授权目标、Agent 团队与 AI 全链路 Trace 观测治理。
 */
import { Card, Tabs } from 'antd';
import { useState } from 'react';
import {
  ProjectConfiguration,
  projectConfigurationLabels,
  type ProjectConfigurationSection,
} from '../components/ProjectConfiguration';
import { AiTracePanel } from '@/domains/admin-ai/components/AiTracePanel';
import { TeamsManagementPage } from '@/domains/admin-ai/pages/TeamsManagementPage';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type SettingsTabKey = ProjectConfigurationSection | 'teams' | 'ai-traces';

export function ProjectSettingsPage() {
  const { currentProject } = useWorkspace();
  const [activeTab, setActiveTab] = useState<SettingsTabKey>('members');

  if (!currentProject) return <ProjectRequiredState />;

  const isCoreSection = activeTab in projectConfigurationLabels;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="项目设置"
        subtitle={`项目：${currentProject.name} · 管理本项目成员、环境、加密凭据、授权目标、Agent 团队与 AI 观测 Trace`}
      />
      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={(key) => setActiveTab(key as SettingsTabKey)}
          items={[
            ...(Object.keys(projectConfigurationLabels) as ProjectConfigurationSection[]).map((key) => ({
              key,
              label: projectConfigurationLabels[key],
            })),
            { key: 'teams', label: 'Agent 团队' },
            { key: 'ai-traces', label: 'AI 观测 Trace' },
          ]}
        />
        {isCoreSection ? (
          <ProjectConfiguration
            project={currentProject}
            section={activeTab as ProjectConfigurationSection}
          />
        ) : activeTab === 'teams' ? (
          <TeamsManagementPage embeddedProjectId={currentProject.id} />
        ) : (
          <AiTracePanel projectId={currentProject.id} />
        )}
      </Card>
    </div>
  );
}
