/**
 * 应用根路由与全局主题/Query/Antd App 装配（全路由 React.lazy 懒加载分包）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App as AntdApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { lazy, Suspense } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, RequireAdmin, RequireAuth } from '@/auth/AuthContext';
import { LoadingView } from '@/components/StatusView';
import { AppLayout } from '@/layouts/AppLayout';

const LoginPage = lazy(() => import('@/pages/Login').then((m) => ({ default: m.LoginPage })));
const DashboardPage = lazy(() => import('@/pages/Dashboard').then((m) => ({ default: m.DashboardPage })));
const OrganizationsPage = lazy(() => import('@/pages/Organizations').then((m) => ({ default: m.OrganizationsPage })));
const ProjectsPage = lazy(() => import('@/pages/Projects').then((m) => ({ default: m.ProjectsPage })));
const ApiTestingPage = lazy(() => import('@/pages/ApiTesting').then((m) => ({ default: m.ApiTestingPage })));
const TestManagementPage = lazy(() => import('@/pages/TestManagement').then((m) => ({ default: m.TestManagementPage })));
const DefectsPage = lazy(() => import('@/pages/Defects').then((m) => ({ default: m.DefectsPage })));
const PublicDefectSharePage = lazy(() => import('@/pages/Defects/PublicShare').then((m) => ({ default: m.PublicDefectSharePage })));
const ReportsPage = lazy(() => import('@/pages/Reports').then((m) => ({ default: m.ReportsPage })));
const NotificationsPage = lazy(() => import('@/pages/Notifications').then((m) => ({ default: m.NotificationsPage })));
const RecycleBinPage = lazy(() => import('@/pages/RecycleBin').then((m) => ({ default: m.RecycleBinPage })));
const AutomationPage = lazy(() => import('@/pages/Automation').then((m) => ({ default: m.AutomationPage })));
const ToolboxPage = lazy(() => import('@/pages/Toolbox').then((m) => ({ default: m.ToolboxPage })));
const AgentWorkbenchPage = lazy(() => import('@/pages/AgentWorkbench').then((m) => ({ default: m.AgentWorkbenchPage })));
const AiCenterPage = lazy(() => import('@/pages/AiCenter').then((m) => ({ default: m.AiCenterPage })));
const AiEvaluationPage = lazy(() => import('@/pages/AiEvaluation').then((m) => ({ default: m.AiEvaluationPage })));
const AuditLogsPage = lazy(() => import('@/pages/AuditLogs').then((m) => ({ default: m.AuditLogsPage })));
const AdminUsersPage = lazy(() => import('@/pages/AdminUsers').then((m) => ({ default: m.AdminUsersPage })));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
});

export function App() {
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: '#1677ff',
          borderRadius: 6,
        },
      }}
    >
      <AntdApp>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <AuthProvider>
              <Suspense fallback={<LoadingView tip="页面加载中..." />}>
                <Routes>
                  <Route path="/login" element={<LoginPage />} />
                  <Route path="/share/defects/:token" element={<PublicDefectSharePage />} />
                  <Route
                    path="/"
                    element={
                      <RequireAuth>
                        <AppLayout />
                      </RequireAuth>
                    }
                  >
                    <Route index element={<Navigate to="/dashboard" replace />} />
                    <Route path="dashboard" element={<DashboardPage />} />
                    <Route path="organizations" element={<OrganizationsPage />} />
                    <Route path="projects" element={<ProjectsPage />} />
                    <Route path="api-testing" element={<ApiTestingPage />} />
                    <Route path="test-management" element={<TestManagementPage />} />
                    <Route path="defects" element={<DefectsPage />} />
                    <Route path="reports" element={<ReportsPage />} />
                    <Route path="notifications" element={<NotificationsPage />} />
                    <Route path="recycle-bin" element={<RecycleBinPage />} />
                    <Route path="automation" element={<AutomationPage />} />
                    <Route path="toolbox" element={<ToolboxPage />} />
                    <Route path="agent-workbench" element={<AgentWorkbenchPage />} />
                    <Route path="ai-center" element={<AiCenterPage />} />
                    <Route path="ai-evaluation" element={<AiEvaluationPage />} />
                    <Route path="audit-logs" element={<AuditLogsPage />} />
                    <Route
                      path="admin/users"
                      element={
                        <RequireAdmin>
                          <AdminUsersPage />
                        </RequireAdmin>
                      }
                    />
                  </Route>
                  <Route path="*" element={<Navigate to="/dashboard" replace />} />
                </Routes>
              </Suspense>
            </AuthProvider>
          </BrowserRouter>
        </QueryClientProvider>
      </AntdApp>
    </ConfigProvider>
  );
}

export default App;
