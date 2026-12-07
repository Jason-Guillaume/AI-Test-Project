/**
 * 需求与测试点独立工作区页（/workspace/requirements）：
 * 复用现有 TestRequirementsPanel，并向全局 SuperAgent 侧栏注册当前页需求上下文。
 */
import { RobotOutlined } from '@ant-design/icons';
import { Button, Card, Space } from 'antd';
import { RequirementCoverageBar } from '../components/RequirementCoverageBar';
import { TestRequirementsPanel } from '../components/TestRequirementsPanel';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function RequirementsPointsPage() {
  const { projectId, currentProject } = useWorkspace();
  const { setPanelOpen } = usePageContext();

  useRegisterPageContext(
    {
      resource_type: 'requirement',
      allowed_actions: ['read', 'propose_draft'],
      summary: `${currentProject?.name ?? ''} · 需求文档与测试点覆盖分析`,
    },
    [projectId, currentProject?.name],
  );

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="需求与测试点"
        subtitle="管理需求文档、业务规则、测试点拆解与覆盖率缺口分析"
        extra={(
          <Button icon={<RobotOutlined />} onClick={() => setPanelOpen(true)}>
            AI 缺口分析
          </Button>
        )}
      />
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <RequirementCoverageBar projectId={projectId} />
        <Card size="small">
          <TestRequirementsPanel projectId={projectId} />
        </Card>
      </Space>
    </div>
  );
}
