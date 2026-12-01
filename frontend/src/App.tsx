/**
 * 应用根路由与全局 Provider 装配：
 * - 双空间清晰边界：普通项目工作台（/workspace/*）与系统管理后台（/admin/*）
 * - 全量 React.lazy 路由级懒加载分包
 * - 本轮冻结 AI 评测与 ASR 评测，不注册对应路由入口
 */
import { QueryClientProvider } from '@tanstack/react-query';
import { App as AntdApp } from 'antd';
import { lazy, Suspense } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ThemeProvider } from '@/app/ThemeProvider';
import { queryClient } from '@/app/queryClient';
import { AuthProvider } from '@/shared/auth/AuthContext';
import { RequireAdmin, RequireAuth } from '@/shared/auth/RouteGuards';
import { LoadingState } from '@/shared/components/StateViews';
import { AdminLayout } from '@/shared/layouts/AdminLayout';
import { WorkspaceLayout } from '@/shared/layouts/WorkspaceLayout';
import { WorkspaceProvider } from '@/shared/workspace/WorkspaceContext';

// 认证与公开分享路由
const LoginPage = lazy(() => import('@/domains/auth/pages/LoginPage').then((m) => ({ default: m.LoginPage })));
const PublicDefectSharePage = lazy(() =>
  import('@/domains/defects/pages/PublicDefectSharePage').then((m) => ({ default: m.PublicDefectSharePage })),
);
const PublicReportSharePage = lazy(() =>
  import('@/domains/reports/pages/PublicReportSharePage').then((m) => ({ default: m.PublicReportSharePage })),
);

// 普通项目工作台页面
const ProjectOverviewPage = lazy(() =>
  import('@/domains/dashboard/pages/ProjectOverviewPage').then((m) => ({ default: m.ProjectOverviewPage })),
);
const TestAssetsPage = lazy(() =>
  import('@/domains/test-management/pages/TestAssetsPage').then((m) => ({ default: m.TestAssetsPage })),
);
const TestPlansPage = lazy(() =>
  import('@/domains/test-management/pages/TestPlansPage').then((m) => ({ default: m.TestPlansPage })),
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
const DefectsPage = lazy(() =>
  import('@/domains/defects/pages/DefectsPage').then((m) => ({ default: m.DefectsPage })),
);
const ReportsPage = lazy(() =>
  import('@/domains/reports/pages/ReportsPage').then((m) => ({ default: m.ReportsPage })),
);
const KnowledgeBasePage = lazy(() =>
  import('@/domains/knowledge/pages/KnowledgeBasePage').then((m) => ({ default: m.KnowledgeBasePage })),
);
const AgentWorkbenchPage = lazy(() =>
  import('@/domains/agent-workbench/pages/AgentWorkbenchPage').then((m) => ({ default: m.AgentWorkbenchPage })),
);
const RecycleBinPage = lazy(() =>
  import('@/domains/recycle-bin/pages/RecycleBinPage').then((m) => ({ default: m.RecycleBinPage })),
);

const ExecutionRecordsPage = lazy(() =>
  import('@/domains/reports/pages/ExecutionRecordsPage').then((m) => ({ default: m.ExecutionRecordsPage })),
);
const ScriptWorkspacePage = lazy(() =>
  import('@/domains/pipelines/pages/ScriptWorkspacePage').then((m) => ({ default: m.ScriptWorkspacePage })),
);

// 系统管理后台页面
const AdminOverviewPage = lazy(() =>
  import('@/domains/admin-system/pages/AdminOverviewPage').then((m) => ({ default: m.AdminOverviewPage })),
);
const UsersManagementPage = lazy(() =>
  import('@/domains/admin-system/pages/UsersManagementPage').then((m) => ({ default: m.UsersManagementPage })),
);
const OrganizationsManagementPage = lazy(() =>
  import('@/domains/admin-system/pages/OrganizationsManagementPage').then((m) => ({
    default: m.OrganizationsManagementPage,
  })),
);
const ProjectGovernancePage = lazy(() =>
  import('@/domains/admin-system/pages/ProjectGovernancePage').then((m) => ({ default: m.ProjectGovernancePage })),
);
const ProjectsManagementPage = lazy(() =>
  import('@/domains/admin-system/pages/ProjectsManagementPage').then((m) => ({
    default: m.ProjectsManagementPage,
  })),
);
const PermissionsAndTokensPage = lazy(() =>
  import('@/domains/admin-system/pages/PermissionsAndTokensPage').then((m) => ({
    default: m.PermissionsAndTokensPage,
  })),
);
const AuditLogsPage = lazy(() =>
  import('@/domains/admin-system/pages/AuditLogsPage').then((m) => ({ default: m.AuditLogsPage })),
);
const SystemSettingsPage = lazy(() =>
  import('@/domains/admin-system/pages/SystemSettingsPage').then((m) => ({ default: m.SystemSettingsPage })),
);
const ModelsManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/ModelsManagementPage').then((m) => ({ default: m.ModelsManagementPage })),
);
const AgentsManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/AgentsManagementPage').then((m) => ({ default: m.AgentsManagementPage })),
);
const SkillsManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/SkillsManagementPage').then((m) => ({ default: m.SkillsManagementPage })),
);
const ToolsManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/ToolsManagementPage').then((m) => ({ default: m.ToolsManagementPage })),
);
const McpManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/McpManagementPage').then((m) => ({ default: m.McpManagementPage })),
);

export function App() {
  return (
    <ThemeProvider>
      <AntdApp>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <AuthProvider>
              <WorkspaceProvider>
                <Suspense fallback={<LoadingState tip="页面模块加载中..." fullHeight />}>
                  <Routes>
                    <Route path="/login" element={<LoginPage />} />
                    <Route path="/share/defects/:token" element={<PublicDefectSharePage />} />
                    <Route path="/share/reports/:token" element={<PublicReportSharePage />} />

                    {/* 空间 1：普通项目工作台 */}
                    <Route
                      path="/workspace"
                      element={
                        <RequireAuth>
                          <WorkspaceLayout />
                        </RequireAuth>
                      }
                    >
                      <Route index element={<Navigate to="/workspace/overview" replace />} />
                      <Route path="overview" element={<ProjectOverviewPage />} />
                      <Route path="test-assets" element={<TestAssetsPage />} />
                      <Route path="test-plans" element={<TestPlansPage />} />
                      <Route path="api-testing" element={<ApiTestingPage />} />
                      <Route path="scenarios" element={<ScenariosPage />} />
                      <Route path="web-testing" element={<WebTestingPage />} />
                      <Route path="data-factory" element={<DataFactoryPage />} />
                      <Route path="mocking" element={<MockServicePage />} />
                      <Route path="security-testing" element={<SecurityTestingPage />} />
                      <Route path="pipelines" element={<LocalPipelinesPage />} />
                      <Route path="execution-records" element={<ExecutionRecordsPage />} />
                      <Route path="scripts" element={<ScriptWorkspacePage />} />
                      <Route path="defects" element={<DefectsPage />} />
                      <Route path="reports" element={<ReportsPage />} />
                      <Route path="knowledge" element={<KnowledgeBasePage />} />
                      <Route path="agent-workbench" element={<AgentWorkbenchPage />} />
                      <Route path="recycle-bin" element={<RecycleBinPage />} />
                    </Route>

                    {/* 空间 2：系统管理后台 */}
                    <Route
                      path="/admin"
                      element={
                        <RequireAdmin>
                          <AdminLayout />
                        </RequireAdmin>
                      }
                    >
                      <Route index element={<Navigate to="/admin/overview" replace />} />
                      <Route path="overview" element={<AdminOverviewPage />} />
                      <Route path="users" element={<UsersManagementPage />} />
                      <Route path="organizations" element={<OrganizationsManagementPage />} />
                      <Route path="projects" element={<ProjectsManagementPage />} />
                      <Route path="projects/:section" element={<ProjectGovernancePage />} />
                      <Route path="permissions" element={<PermissionsAndTokensPage />} />
                      <Route path="models" element={<ModelsManagementPage />} />
                      <Route path="agents" element={<AgentsManagementPage />} />
                      <Route path="skills" element={<SkillsManagementPage />} />
                      <Route path="tools" element={<ToolsManagementPage />} />
                      <Route path="mcp" element={<McpManagementPage />} />
                      <Route path="audit-logs" element={<AuditLogsPage />} />
                      <Route path="settings" element={<SystemSettingsPage />} />
                    </Route>

                    {/* 兼容旧路由重定向 */}
                    <Route path="/" element={<Navigate to="/workspace/overview" replace />} />
                    <Route path="/dashboard" element={<Navigate to="/workspace/overview" replace />} />
                    <Route path="/projects" element={<Navigate to="/admin/projects" replace />} />
                    <Route path="*" element={<Navigate to="/workspace/overview" replace />} />
                  </Routes>
                </Suspense>
              </WorkspaceProvider>
            </AuthProvider>
          </BrowserRouter>
        </QueryClientProvider>
      </AntdApp>
    </ThemeProvider>
  );
}

export default App;
