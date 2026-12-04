/**
 * 独立系统管理后台路由表（/admin/*），包含 6 类 AI 能力中心治理页。
 */
import { lazy } from 'react';
import { Navigate, Route } from 'react-router-dom';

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
const SystemSettingsPage = lazy(() =>
  import('@/domains/admin-system/pages/SystemSettingsPage').then((m) => ({ default: m.SystemSettingsPage })),
);
const TeamsManagementPage = lazy(() =>
  import('@/domains/admin-ai/pages/TeamsManagementPage').then((m) => ({ default: m.TeamsManagementPage })),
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

export const adminRouteElements = (
  <>
    <Route index element={<Navigate to="/admin/overview" replace />} />
    <Route path="overview" element={<AdminOverviewPage />} />
    <Route path="users" element={<UsersManagementPage />} />
    <Route path="organizations" element={<OrganizationsManagementPage />} />
    <Route path="projects" element={<ProjectsManagementPage />} />
    <Route path="projects/:section" element={<ProjectGovernancePage />} />
    <Route path="permissions" element={<PermissionsAndTokensPage />} />
    <Route path="teams" element={<TeamsManagementPage />} />
    <Route path="models" element={<ModelsManagementPage />} />
    <Route path="agents" element={<AgentsManagementPage />} />
    <Route path="skills" element={<SkillsManagementPage />} />
    <Route path="tools" element={<ToolsManagementPage />} />
    <Route path="mcp" element={<McpManagementPage />} />
    <Route
      path="audit-logs/*"
      element={
        <Navigate
          to="/admin/overview"
          replace
          state={{ notice: '独立审计日志界面已下线，系统内部安全留痕仍在后台正常运行。' }}
        />
      }
    />
    <Route path="settings" element={<SystemSettingsPage />} />
  </>
);
