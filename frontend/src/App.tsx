/**
 * 应用根路由与全局 Provider 装配：
 * - 双空间清晰边界：普通项目工作台（/workspace/*）与系统管理后台（/admin/*）
 * - 全局 PageContextProvider 贯通全站业务页与共享 SuperAgent 侧栏
 * - 路由按空间拆分并全量 React.lazy 懒加载
 */
import { QueryClientProvider } from '@tanstack/react-query';
import { App as AntdApp } from 'antd';
import { lazy, Suspense } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ThemeProvider } from '@/app/ThemeProvider';
import { adminRouteElements } from '@/app/adminRoutes';
import { queryClient } from '@/app/queryClient';
import { workspaceRouteElements } from '@/app/workspaceRoutes';
import { AuthProvider } from '@/shared/auth/AuthContext';
import { RequireAdmin, RequireAuth } from '@/shared/auth/RouteGuards';
import { LoadingState } from '@/shared/components/StateViews';
import { PageContextProvider } from '@/shared/context/PageContext';
import { WorkspaceProvider } from '@/shared/workspace/WorkspaceContext';

const AdminLayout = lazy(() => import('@/shared/layouts/AdminLayout').then((m) => ({ default: m.AdminLayout })));
const WorkspaceLayout = lazy(() => import('@/shared/layouts/WorkspaceLayout').then((m) => ({ default: m.WorkspaceLayout })));
const LoginPage = lazy(() => import('@/domains/auth/pages/LoginPage').then((m) => ({ default: m.LoginPage })));
const PublicDefectSharePage = lazy(() =>
  import('@/domains/defects/pages/PublicDefectSharePage').then((m) => ({ default: m.PublicDefectSharePage })),
);
const PublicReportSharePage = lazy(() =>
  import('@/domains/reports/pages/PublicReportSharePage').then((m) => ({ default: m.PublicReportSharePage })),
);

export function App() {
  return (
    <ThemeProvider>
      <AntdApp>
        <QueryClientProvider client={queryClient}>
          <BrowserRouter>
            <AuthProvider>
              <WorkspaceProvider>
                <PageContextProvider>
                  <Suspense fallback={<LoadingState tip="页面模块加载中..." fullHeight />}>
                    <Routes>
                      <Route path="/login" element={<LoginPage />} />
                      <Route path="/share/defects/:token" element={<PublicDefectSharePage />} />
                      <Route path="/share/reports/:token" element={<PublicReportSharePage />} />

                      <Route
                        path="/workspace"
                        element={
                          <RequireAuth>
                            <WorkspaceLayout />
                          </RequireAuth>
                        }
                      >
                        {workspaceRouteElements}
                      </Route>

                      <Route
                        path="/admin"
                        element={
                          <RequireAdmin>
                            <AdminLayout />
                          </RequireAdmin>
                        }
                      >
                        {adminRouteElements}
                      </Route>

                      <Route path="/" element={<Navigate to="/workspace/overview" replace />} />
                      <Route path="/dashboard" element={<Navigate to="/workspace/overview" replace />} />
                      <Route path="/projects" element={<Navigate to="/admin/projects" replace />} />
                      <Route path="*" element={<Navigate to="/workspace/overview" replace />} />
                    </Routes>
                  </Suspense>
                </PageContextProvider>
              </WorkspaceProvider>
            </AuthProvider>
          </BrowserRouter>
        </QueryClientProvider>
      </AntdApp>
    </ThemeProvider>
  );
}

export default App;
