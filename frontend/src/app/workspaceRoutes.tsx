/**
 * 项目工作台路由表（/workspace/*），保留全部历史深链接兼容。
 */
import { lazy } from 'react';
import { Navigate, Route } from 'react-router-dom';

const ProjectOverviewPage = lazy(() =>
  import('@/domains/dashboard/pages/ProjectOverviewPage').then((m) => ({ default: m.ProjectOverviewPage })),
);
const RequirementsPointsPage = lazy(() =>
  import('@/domains/test-management/pages/RequirementsPointsPage').then((m) => ({ default: m.RequirementsPointsPage })),
);
const TestAssetsPage = lazy(() =>
  import('@/domains/test-management/pages/TestAssetsPage').then((m) => ({ default: m.TestAssetsPage })),
);
const ApiManagementPage = lazy(() =>
  import('@/domains/api-testing/pages/ApiManagementPage').then((m) => ({ default: m.ApiManagementPage })),
);
const ApiTestingPage = lazy(() =>
  import('@/domains/api-testing/pages/ApiTestingPage').then((m) => ({ default: m.ApiTestingPage })),
);
const ScenariosPage = lazy(() =>
  import('@/domains/scenarios/pages/ScenariosPage').then((m) => ({ default: m.ScenariosPage })),
);
const WebTestingPage = lazy(() =>
  import('@/domains/web-testing/pages/WebTestingPage').then((m) => ({ default: m.WebTestingPage })),
);
const DataFactoryPage = lazy(() =>
  import('@/domains/data-factory/pages/DataFactoryPage').then((m) => ({ default: m.DataFactoryPage })),
);
const MockServicePage = lazy(() =>
  import('@/domains/mocking/pages/MockServicePage').then((m) => ({ default: m.MockServicePage })),
);
const SecurityTestingPage = lazy(() =>
  import('@/domains/security-testing/pages/SecurityTestingPage').then((m) => ({ default: m.SecurityTestingPage })),
);
const LocalPipelinesPage = lazy(() =>
  import('@/domains/pipelines/pages/LocalPipelinesPage').then((m) => ({ default: m.LocalPipelinesPage })),
);
const ScriptWorkspacePage = lazy(() =>
  import('@/domains/pipelines/pages/ScriptWorkspacePage').then((m) => ({ default: m.ScriptWorkspacePage })),
);
const ExecutionRecordsPage = lazy(() =>
  import('@/domains/reports/pages/ExecutionRecordsPage').then((m) => ({ default: m.ExecutionRecordsPage })),
);
const DefectsPage = lazy(() =>
  import('@/domains/defects/pages/DefectsPage').then((m) => ({ default: m.DefectsPage })),
);
const ReportsPage = lazy(() =>
  import('@/domains/reports/pages/ReportsPage').then((m) => ({ default: m.ReportsPage })),
);
const KnowledgeBasePage = lazy(() =>
  import('@/domains/knowledge/pages/KnowledgeBasePage').then((m) => ({ default: m.KnowledgeBasePage })),
);
const TaskComposerPage = lazy(() =>
  import('@/domains/agent-workbench/pages/TaskComposerPage').then((m) => ({ default: m.TaskComposerPage })),
);
const AgentWorkbenchPage = lazy(() =>
  import('@/domains/agent-workbench/pages/AgentWorkbenchPage').then((m) => ({ default: m.AgentWorkbenchPage })),
);
const MyTasksPage = lazy(() =>
  import('@/domains/agent-workbench/pages/MyTasksPage').then((m) => ({ default: m.MyTasksPage })),
);
const HumanInboxPage = lazy(() =>
  import('@/domains/agent-workbench/pages/HumanInboxPage').then((m) => ({ default: m.HumanInboxPage })),
);
const ProjectSettingsPage = lazy(() =>
  import('@/domains/projects/pages/ProjectSettingsPage').then((m) => ({ default: m.ProjectSettingsPage })),
);
const RecycleBinPage = lazy(() =>
  import('@/domains/recycle-bin/pages/RecycleBinPage').then((m) => ({ default: m.RecycleBinPage })),
);

export const workspaceRouteElements = (
  <>
    <Route index element={<Navigate to="/workspace/overview" replace />} />
    <Route path="ai/new" element={<TaskComposerPage />} />
    <Route path="ai/workbench" element={<AgentWorkbenchPage />} />
    <Route path="ai/workbench/:taskId" element={<AgentWorkbenchPage />} />
    <Route path="ai/tasks" element={<MyTasksPage />} />
    <Route path="ai/inbox" element={<HumanInboxPage />} />
    <Route path="agent-workbench" element={<AgentWorkbenchPage />} />
    <Route path="overview" element={<ProjectOverviewPage />} />
    <Route path="requirements" element={<RequirementsPointsPage />} />
    <Route path="test-cases" element={<TestAssetsPage />} />
    <Route path="test-assets" element={<TestAssetsPage />} />
    {/* 测试计划已下线：旧链接重定向到用例库，并提示历史运行在执行记录中可查 */}
    <Route path="test-plans" element={<Navigate to="/workspace/test-cases" replace state={{ notice: '测试计划已下线：请在用例库中直接运行用例或执行集，历史计划运行可在「执行记录」中查看。' }} />} />
    <Route path="api-management" element={<ApiManagementPage />} />
    <Route path="api-testing" element={<ApiTestingPage />} />
    <Route path="scenarios" element={<ScenariosPage />} />
    <Route path="web-testing" element={<WebTestingPage />} />
    <Route path="scripts" element={<ScriptWorkspacePage />} />
    <Route path="security-testing" element={<SecurityTestingPage />} />
    <Route path="data-factory" element={<DataFactoryPage />} />
    <Route path="mocking" element={<MockServicePage />} />
    <Route path="knowledge" element={<KnowledgeBasePage />} />
    <Route path="pipelines" element={<LocalPipelinesPage />} />
    <Route path="pipelines/:pipelineId" element={<LocalPipelinesPage />} />
    <Route path="execution-records" element={<ExecutionRecordsPage />} />
    <Route path="defects" element={<DefectsPage />} />
    <Route path="reports" element={<ReportsPage />} />
    <Route path="settings" element={<ProjectSettingsPage />} />
    <Route path="recycle-bin" element={<RecycleBinPage />} />
  </>
);
