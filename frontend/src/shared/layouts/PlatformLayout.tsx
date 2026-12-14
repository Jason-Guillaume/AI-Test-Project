import {
  AppstoreOutlined,
  BulbOutlined,
  InboxOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  RobotOutlined,
  SearchOutlined,
  SettingOutlined,
  SyncOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Avatar, Button, Dropdown, Grid, Menu, Select, Tooltip } from 'antd';
import { Suspense, lazy, useEffect, useState, type ReactNode } from 'react';
import { Link, Outlet, matchPath, useLocation, useNavigate } from 'react-router-dom';
import { usePlatformTheme } from '@/app/ThemeProvider';
import { useAuth } from '@/shared/auth/AuthContext';
import { BrandMark } from '@/shared/components/BrandMark';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';
import { NotificationsMenu } from './NotificationsMenu';

const SuperAgentPanel = lazy(() => import('@/shared/components/SuperAgentPanel').then((m) => ({ default: m.SuperAgentPanel })));

interface NavigationRoute { path: string; name: string; icon: ReactNode; }
interface NavigationGroup { label: string; routes: NavigationRoute[]; }

function ThemeMenu() {
  const { preference, setPreference } = usePlatformTheme();
  return (
    <Dropdown
      menu={{
        selectable: true,
        selectedKeys: [preference],
        items: [
          { key: 'light', label: '浅色主题', onClick: () => setPreference('light') },
          { key: 'dark', label: '深色主题', onClick: () => setPreference('dark') },
          { key: 'system', label: '跟随系统', onClick: () => setPreference('system') },
        ],
      }}
      trigger={['click']}
    >
      <Button type="text" aria-label="切换主题" icon={<BulbOutlined />} />
    </Dropdown>
  );
}

function WorkspaceSelector() {
  const { projects, projectId, setProjectId, loading } = useWorkspace();
  return (
    <Select
      aria-label="当前项目"
      className="atp-project-selector"
      size="small"
      loading={loading}
      placeholder="选择当前项目"
      notFoundContent="暂无可访问项目"
      value={projectId ?? undefined}
      onChange={setProjectId}
      showSearch
      optionFilterProp="label"
      options={projects.map((project) => ({ value: project.id, label: project.name }))}
    />
  );
}

function WorkspaceOutlet() {
  const { projectId, projectError, loading, refreshWorkspace } = useWorkspace();
  if (!projectId && loading) return <LoadingState tip="正在加载工作台项目…" />;
  if (!projectId && projectError) return <ErrorState error={projectError} onRetry={() => void refreshWorkspace()} />;
  return <Outlet key={projectId} />;
}

export function PlatformLayout({
  space,
  navigation,
}: {
  space: 'workspace' | 'admin';
  navigation: NavigationGroup[];
}) {
  const { user, logout } = useAuth();
  const { mode } = usePlatformTheme();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const screens = Grid.useBreakpoint();
  const { panelOpen, togglePanel } = usePageContext();
  const [collapsed, setCollapsed] = useState<boolean>();
  const compact = collapsed ?? !screens.lg;
  const admin = space === 'admin';
  const routes = navigation.flatMap((group) => group.routes);
  const active =
    routes.find((route) => route.path === pathname) ??
    routes.find((route) => matchPath({ path: route.path, end: false }, pathname));
  const spaceName = admin ? '系统管理后台' : '项目工作台';
  const switchTo = admin ? '/workspace/overview' : '/admin/overview';
  const inAiRoute = pathname.startsWith('/workspace/ai') || pathname.startsWith('/workspace/agent-workbench');

  // 业务页面快捷键 Alt+A / Cmd+Shift+K 呼出或收起上下文 SuperAgent 助手
  useEffect(() => {
    if (admin || inAiRoute) return;
    function onKeyDown(event: KeyboardEvent) {
      if ((event.altKey && event.key.toLowerCase() === 'a') || ((event.metaKey || event.ctrlKey) && event.shiftKey && event.key.toLowerCase() === 'k')) {
        event.preventDefault();
        togglePanel();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [admin, inAiRoute, togglePanel]);

  return (
    <div className="atp-platform" data-space={space}>
      <header className="atp-topbar">
        <Link to={admin ? '/admin' : '/workspace'} className="atp-brand" aria-label="AI-Test 首页">
          <BrandMark />
          <strong>AI-Test</strong>
        </Link>
        <span className="atp-space-name">{spaceName}</span>
        {!admin && <WorkspaceSelector />}
        <div className="atp-topbar-actions">
          <Select
            aria-label="搜索页面"
            className="atp-route-search"
            size="small"
            placeholder="搜索页面或功能"
            prefix={<SearchOutlined />}
            showSearch
            optionFilterProp="label"
            value={undefined}
            onChange={(path: string) => navigate(path)}
            options={routes.map((route) => ({ label: route.name, value: route.path }))}
          />
          {!admin && (
            <>
              <Tooltip title="查看运行中任务">
                <Button size="small" type="text" aria-label="任务" icon={<SyncOutlined />} onClick={() => navigate('/workspace/ai/tasks')}>
                  <span className="atp-action-label">任务</span>
                </Button>
              </Tooltip>
              <Tooltip title="打开待处理事项 Inbox">
                <Button size="small" type="text" aria-label="待处理" icon={<InboxOutlined />} onClick={() => navigate('/workspace/ai/inbox')}>
                  <span className="atp-action-label">待处理</span>
                </Button>
              </Tooltip>
              {!inAiRoute ? (
                <Tooltip title={panelOpen ? '收起 SuperAgent 助手（Alt+A）' : '展开 SuperAgent 助手（Alt+A）'}>
                  <Button
                    size="small"
                    type={panelOpen ? 'primary' : 'default'}
                    aria-label="SuperAgent"
                    icon={<RobotOutlined />}
                    onClick={togglePanel}
                  >
                    <span className="atp-action-label">SuperAgent</span>
                  </Button>
                </Tooltip>
              ) : null}
            </>
          )}
          <NotificationsMenu userId={user?.id} />
          <ThemeMenu />
          {(admin || user?.is_admin) && (
            <Tooltip title={admin ? '进入项目工作台' : '进入系统管理后台'}>
              <Button
                type="text"
                aria-label={admin ? '进入项目工作台' : '进入系统管理后台'}
                icon={admin ? <AppstoreOutlined /> : <SettingOutlined />}
                onClick={() => navigate(switchTo)}
              />
            </Tooltip>
          )}
          <Dropdown
            trigger={['click']}
            menu={{
              items: [{
                key: 'logout',
                label: '退出登录',
                icon: <LogoutOutlined />,
                onClick: async () => {
                  await logout();
                  navigate('/login', { replace: true });
                },
              }],
            }}
          >
            <Button type="text" aria-label="用户菜单" className="atp-user-button">
              <Avatar size="small" icon={<UserOutlined />} />
              <span>{user?.full_name || user?.username}</span>
            </Button>
          </Dropdown>
        </div>
      </header>
      <div className="atp-platform-body">
        <aside className="atp-sidebar" data-compact={compact}>
          <nav aria-label={spaceName}>
            <Menu
              mode="inline"
              theme={mode}
              inlineCollapsed={compact}
              selectedKeys={active ? [active.path] : []}
              defaultOpenKeys={navigation.map((group) => group.label)}
              items={navigation.map((group) => ({
                key: group.label,
                label: group.label,
                icon: group.routes[0]?.icon,
                children: group.routes.map((route) => ({
                  key: route.path,
                  title: route.name,
                  icon: route.icon,
                  label: (
                    <Link to={route.path} aria-current={active?.path === route.path ? 'page' : undefined}>
                      {route.name}
                    </Link>
                  ),
                })),
              }))}
            />
          </nav>
          <Button
            type="text"
            icon={compact ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
            onClick={() => setCollapsed(!compact)}
            aria-label={compact ? '展开侧边栏' : '收起侧边栏'}
            aria-expanded={!compact}
          >
            {!compact && '收起侧边栏'}
          </Button>
        </aside>
        <main id="main-content" className="atp-page-container">
          <Suspense fallback={<LoadingState tip="正在加载页面…" />}>
            {admin ? <Outlet /> : <WorkspaceOutlet />}
          </Suspense>
        </main>
        {!admin && panelOpen ? (
          <Suspense fallback={null}>
            <SuperAgentPanel />
          </Suspense>
        ) : null}
      </div>
    </div>
  );
}
