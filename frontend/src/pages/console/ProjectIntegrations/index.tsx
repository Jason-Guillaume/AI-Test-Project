/**
 * 项目集成页面（项目设置 → 项目集成）。
 *
 * 统一承载项目侧的两个集成页签：
 * - 代码仓库（repositories）：绑定阿里云云效 Codeup 仓库，测试只读访问、查询真实分支与设置默认分支。
 * - 流水线平台（pipelines）：添加并管理 Jenkins 及后续兼容流水线平台，区分「可以连接」与「有权触发构建」。
 *
 * 旧地址 /console/automation-integration 自动重定向至此页的「流水线平台」页签，原有连接无缝保留。
 */
import { Tabs } from 'antd';
import { useSearchParams } from 'react-router-dom';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { PageContainer } from '@/shared/ui/PageState';
import { ProjectRequired } from '@/pages/console/AutomationCenter/shared';
import { CodeRepositoriesTab } from './CodeRepositoriesTab';
import { PipelinePlatformsTab } from './PipelinePlatformsTab';

type IntegrationTabKey = 'repositories' | 'pipelines';

/** 项目设置 → 项目集成主页面。 */
export function ConsoleProjectIntegrationsPage() {
  const { currentProjectId: selectedProjectId } = useConsoleScope();
  const [searchParams, setSearchParams] = useSearchParams();
  const linkedProjectId = Number(searchParams.get('projectId'));
  const currentProjectId = Number.isSafeInteger(linkedProjectId) && linkedProjectId > 0 ? linkedProjectId : selectedProjectId;
  const rawTab = searchParams.get('tab');
  const activeTab: IntegrationTabKey = rawTab === 'pipelines' ? 'pipelines' : 'repositories';

  return (
    <PageContainer>
      <ProjectRequired projectId={currentProjectId} />
      <Tabs
        activeKey={activeTab}
        onChange={(key) => {
          // 同步 tab 到 URL 查询参数，支持刷新和深链直接定位页签。
          const next = new URLSearchParams(searchParams);
          next.set('tab', key);
          setSearchParams(next, { replace: true });
        }}
        items={[
          {
            key: 'repositories',
            label: '代码仓库',
            children: <CodeRepositoriesTab projectId={currentProjectId} />,
          },
          {
            key: 'pipelines',
            label: '流水线平台',
            children: <PipelinePlatformsTab projectId={currentProjectId} />,
          },
        ]}
      />
    </PageContainer>
  );
}
