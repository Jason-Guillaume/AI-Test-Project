/**
 * 统一应用壳布局（基于 Ant Design ProComponents ProLayout）。
 * 严禁为尚未实现后端的业务创建虚假菜单或空页面，仅暴露已真实落地的 P1 菜单。
 */
import {
  ApartmentOutlined,
  ApiOutlined,
  AuditOutlined,
  BarChartOutlined,
  BellOutlined,
  BugOutlined,
  CheckSquareOutlined,
  DashboardOutlined,
  DeleteOutlined,
  DeploymentUnitOutlined,
  ExperimentOutlined,
  LogoutOutlined,
  ProjectOutlined,
  RobotOutlined,
  SettingOutlined,
  TeamOutlined,
  ToolOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { ProLayout } from '@ant-design/pro-components';
import { App, Avatar, Dropdown, Space, Tag } from 'antd';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/auth/AuthContext';

export function AppLayout() {
  const { user, logout } = useAuth();
  const { message } = App.useApp();
  const location = useLocation();
  const navigate = useNavigate();

  const routes = [
    { path: '/dashboard', name: '工作台', icon: <DashboardOutlined /> },
    { path: '/organizations', name: '组织管理', icon: <ApartmentOutlined /> },
    { path: '/projects', name: '项目管理', icon: <ProjectOutlined /> },
    { path: '/api-testing', name: '接口管理', icon: <ApiOutlined /> },
    { path: '/test-management', name: '测试管理', icon: <CheckSquareOutlined /> },
    { path: '/defects', name: '缺陷管理', icon: <BugOutlined /> },
    { path: '/reports', name: '报告中心', icon: <BarChartOutlined /> },
    { path: '/notifications', name: '通知中心', icon: <BellOutlined /> },
    { path: '/recycle-bin', name: '统一回收站', icon: <DeleteOutlined /> },
    { path: '/automation', name: '自动化中心', icon: <DeploymentUnitOutlined /> },
    { path: '/toolbox', name: '测试工程能力', icon: <ToolOutlined /> },
    { path: '/agent-workbench', name: 'Agent 工作台', icon: <RobotOutlined /> },
    { path: '/ai-center', name: 'AI 治理中心', icon: <SettingOutlined /> },
    { path: '/ai-evaluation', name: 'AI 评测中心', icon: <ExperimentOutlined /> },
    { path: '/audit-logs', name: '操作审计', icon: <AuditOutlined /> },
    ...(user?.is_admin
      ? [{ path: '/admin/users', name: '用户管理', icon: <TeamOutlined /> }]
      : []),
  ];

  const handleLogout = async () => {
    await logout();
    message.success('已安全退出登录');
    navigate('/login', { replace: true });
  };

  return (
    <ProLayout
      title="AI-Test V2"
      layout="mix"
      fixSiderbar
      fixedHeader
      location={{ pathname: location.pathname }}
      route={{ path: '/', routes }}
      menuItemRender={(item, dom) => (
        <a
          onClick={(e) => {
            e.preventDefault();
            if (item.path) navigate(item.path);
          }}
        >
          {dom}
        </a>
      )}
      avatarProps={{
        icon: <UserOutlined />,
        size: 'small',
        title: (
          <Space size={6}>
            <span>{user?.full_name || user?.username}</span>
            {user?.is_admin ? <Tag color="blue">管理员</Tag> : null}
          </Space>
        ),
        render: (_, dom) => (
          <Dropdown
            menu={{
              items: [
                {
                  key: 'logout',
                  icon: <LogoutOutlined />,
                  label: '退出登录',
                  onClick: () => void handleLogout(),
                },
              ],
            }}
          >
            <Space style={{ cursor: 'pointer' }}>
              <Avatar size="small" icon={<UserOutlined />} />
              {dom}
            </Space>
          </Dropdown>
        ),
      }}
    >
      <Outlet />
    </ProLayout>
  );
}
