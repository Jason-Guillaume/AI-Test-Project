/**
 * 应用根路由与全局主题/Query/Antd App 装配。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { App as AntdApp, ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, RequireAdmin, RequireAuth } from '@/auth/AuthContext';
import { AppLayout } from '@/layouts/AppLayout';
import { AdminUsersPage } from '@/pages/AdminUsers';
import { AgentWorkbenchPage } from '@/pages/AgentWorkbench';
import { AiCenterPage } from '@/pages/AiCenter';
import { AiEvaluationPage } from '@/pages/AiEvaluation';
import { ApiTestingPage } from '@/pages/ApiTesting';
import { AuditLogsPage } from '@/pages/AuditLogs';
import { AutomationPage } from '@/pages/Automation';
import { DashboardPage } from '@/pages/Dashboard';
import { DefectsPage } from '@/pages/Defects';
import { PublicDefectSharePage } from '@/pages/Defects/PublicShare';
import { LoginPage } from '@/pages/Login';
import { OrganizationsPage } from '@/pages/Organizations';
import { ProjectsPage } from '@/pages/Projects';
import { ReportsPage } from '@/pages/Reports';
import { TestManagementPage } from '@/pages/TestManagement';
import { ToolboxPage } from '@/pages/Toolbox';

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
            </AuthProvider>
          </BrowserRouter>
        </QueryClientProvider>
      </AntdApp>
    </ConfigProvider>
  );
}

export default App;
