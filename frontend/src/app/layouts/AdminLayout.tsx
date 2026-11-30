// 平台管理端布局：左侧菜单 + 顶部用户菜单。仅平台管理员可进入。
// 真正的权限拦截由路由层的 RequireAdmin 完成，本组件只做展示与导航。
import { Button, Layout, Menu, Dropdown, Avatar } from 'antd';
import {
  AppstoreOutlined,
  CloseOutlined,
  DashboardOutlined,
  CloudOutlined,
  ApiOutlined,
  ProjectOutlined,
  TeamOutlined,
  LogoutOutlined,
  MenuOutlined,
  UserOutlined,
  RobotOutlined,
  BarChartOutlined,
  BulbOutlined,
  ToolOutlined,
  FileTextOutlined,
  DeleteOutlined,
} from '@ant-design/icons';
import { useMemo, useState } from 'react';
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/app/providers/AuthProvider';
import { PlatformRoleTag } from '@/features/identity/components/RoleTag';
import { RouteErrorBoundary } from '@/app/router/AppErrorBoundary';
import { isNarrowViewport } from '@/shared/lib/viewport';

// antd Layout 的子部件解构，用于组合侧边栏/头部/内容区。
const { Header, Sider, Content } = Layout;

/**
 * 左侧导航项配置：key 必须与 App.tsx 中的路由 path 完全一致，
 * 否则 selectedKeys 无法高亮当前菜单。
 */
const MENU_ITEMS = [
  { key: '/admin/dashboard', icon: <DashboardOutlined />, label: '管理首页' }, // 管理首页
  { key: '/admin/users', icon: <TeamOutlined />, label: '用户管理' }, // 用户管理
  { key: '/admin/organizations', icon: <AppstoreOutlined />, label: '组织管理' }, // 组织管理
  { key: '/admin/projects', icon: <ProjectOutlined />, label: '项目管理' }, // 项目管理
  { key: '/admin/recycle-bin', icon: <DeleteOutlined />, label: '数据管理 · 回收站' },
  { key: '/admin/knowledge', icon: <FileTextOutlined />, label: '项目知识库' },
  { key: '/admin/model-configs', icon: <ApiOutlined />, label: '模型中心' }, // 统一模型中心
  { key: '/admin/environments', icon: <CloudOutlined />, label: '环境配置' }, // 环境配置
  { key: '/admin/agents', icon: <RobotOutlined />, label: 'Agent' },
  { key: '/admin/agent-runtime', icon: <BarChartOutlined />, label: 'Agent 运行质量' },
  { key: '/admin/mcp', icon: <ApiOutlined />, label: 'Agent MCP 工具' },
  { key: '/admin/skills', icon: <BulbOutlined />, label: 'Skill' },
  { key: '/admin/tools', icon: <ToolOutlined />, label: '工具' },
];

/**
 * 平台管理端布局：左侧导航 + 顶部用户菜单 + 路由出口。
 *
 * 不发请求（不拉取任何数据）；只依赖 useAuth 的当前用户做展示与登出。
 * 空态：user 为 null 时用户名与角色标签不渲染，但布局照常展示，
 * 因为到达此处必然已通过 RequireAdmin 守卫。
 */
export function AdminLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth(); // 当前用户与登出操作
  const [narrowViewport, setNarrowViewport] = useState(isNarrowViewport);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(isNarrowViewport);

  // 高亮当前菜单：用前缀匹配，这样 /admin/users/123 也会高亮“用户管理”。
  const selectedKey = useMemo(() => {
    const match = MENU_ITEMS.find((item) =>
      location.pathname.startsWith(item.key),
    );
    // 未匹配到时回退到管理首页，避免出现全灰菜单。
    return match?.key ?? '/admin/dashboard';
  }, [location.pathname]);

  // 顶部用户菜单：角色为只读展示项（disabled），唯一可操作项是退出登录。
  const userMenu = {
    items: [
      {
        key: 'role',
        // 只读项：把角色展示为禁用菜单，提示其不可切换。
        label: (
          <span className="app-user-identity">{user?.username}{user && <PlatformRoleTag role={user.role} />}</span>
        ),
        disabled: true,
      },
      {
        key: 'logout',
        icon: <LogoutOutlined />,
        label: '退出登录',
        onClick: async () => {
          await logout(); // 先等后端登出接口完成，失败也会清除本地态
          navigate('/login', { replace: true }); // replace 避免登录页留在历史记录中
        },
      },
    ],
  };

  return (
    <Layout className="app-layout">
      {narrowViewport && !sidebarCollapsed && <button className="app-nav-scrim" type="button" aria-label="关闭导航" onClick={() => setSidebarCollapsed(true)} />}
      <Sider
        className={`app-sidebar${narrowViewport && !sidebarCollapsed ? ' app-sidebar--mobile-open' : ''}`}
        theme="light"
        width={248}
        collapsed={sidebarCollapsed}
        collapsedWidth={narrowViewport ? 0 : 72}
        breakpoint="lg"
        trigger={null}
        onBreakpoint={(broken) => { setNarrowViewport(broken); setSidebarCollapsed(broken); }}
        onCollapse={setSidebarCollapsed}
      >
        <div className="app-brand">
          <span className="app-brand-mark" aria-hidden="true">Q</span>
          <span className="app-brand-copy">
            <span className="app-brand-name">测试开发平台</span>
            <span className="app-brand-caption">PLATFORM CONTROL</span>
          </span>
        </div>
        <Menu
          className="app-sidebar-menu"
          theme="light"
          mode="inline"
          selectedKeys={[selectedKey]}
          onClick={() => { if (narrowViewport) setSidebarCollapsed(true); }}
          items={MENU_ITEMS.map((item) => ({
            ...item,
            title: item.label,
            // 用 Link 替换纯文本，让菜单项走路由跳转而不是 href 刷新。
            label: <Link to={item.key}>{item.label}</Link>,
          }))}
        />
      </Sider>
      <Layout>
        <Header className="app-topbar">
          <div className="app-topbar-left">
            <Button
              className="app-sidebar-toggle"
              type="text"
              aria-label={sidebarCollapsed ? '展开导航' : '收起导航'}
              aria-expanded={!sidebarCollapsed}
              icon={narrowViewport && !sidebarCollapsed ? <CloseOutlined /> : <MenuOutlined />}
              onClick={() => setSidebarCollapsed((collapsed) => !collapsed)}
            />
            <div className="app-admin-context">平台管理<span>/ 全局治理</span></div>
          </div>
          <div className="app-topbar-actions">
            <Button
              icon={<AppstoreOutlined />}
              onClick={() => navigate('/console')}
            >
              用户工作台
            </Button>
            <Dropdown menu={userMenu} placement="bottomRight" trigger={narrowViewport ? ['click'] : ['hover', 'click']}>
              <Button type="text" className="app-user-trigger" aria-label={`用户菜单，${user?.username ?? ''}`}>
                <Avatar size={30} icon={<UserOutlined />} />
                <span className="app-user-name">{user?.username}</span>
                {user && <span className="app-user-role"><PlatformRoleTag role={user.role} /></span>}
              </Button>
            </Dropdown>
          </div>
        </Header>
        <Content className="app-content">
          <RouteErrorBoundary><Outlet /></RouteErrorBoundary>
        </Content>
      </Layout>
    </Layout>
  );
}
