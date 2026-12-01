/**
 * 系统管理后台布局（/admin/*）：
 * 与普通项目工作台保持清晰空间边界，集中承载组织权限、AI 治理资产、审计日志与系统配置。
 */
import {
  ApartmentOutlined,
  ApiOutlined,
  AppstoreOutlined,
  AuditOutlined,
  CloudServerOutlined,
  KeyOutlined,
  LogoutOutlined,
  RobotOutlined,
  RollbackOutlined,
  SettingOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  ToolOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { ProLayout } from '@ant-design/pro-components';
import { App, Avatar, Button, Dropdown, Space, Tag } from 'antd';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/shared/auth/AuthContext';

const ADMIN_ROUTES = [
  { path: '/admin/users', name: '用户管理', icon: <TeamOutlined /> },
  { path: '/admin/organizations', name: '组织管理', icon: <ApartmentOutlined /> },
  { path: '/admin/permissions', name: '权限与令牌', icon: <KeyOutlined /> },
  { path: '/admin/models', name: '模型管理', icon: <CloudServerOutlined /> },
  { path: '/admin/agents', name: 'Agent 管理', icon: <RobotOutlined /> },
  { path: '/admin/skills', name: 'Skill 管理', icon: <ThunderboltOutlined /> },
  { path: '/admin/tools', name: 'Tool 管理', icon: <ToolOutlined /> },
  { path: '/admin/mcp', name: 'MCP 管理', icon: <ApiOutlined /> },
  { path: '/admin/audit-logs', name: '审计日志', icon: <AuditOutlined /> },
  { path: '/admin/settings', name: '系统配置', icon: <SettingOutlined /> },
];

export function AdminLayout() {
  const { user, logout } = useAuth();
  const { message } = App.useApp();
  const location = useLocation();
  const navigate = useNavigate();

  const handleLogout = async () => {
    await logout();
    message.success('已安全退出登录');
    navigate('/login', { replace: true });
  };

  return (
    <ProLayout
      title="系统管理后台"
      layout="mix"
      fixSiderbar
      fixedHeader
      siderWidth={212}
      token={{
        header: {
          colorBgHeader: '#0f172a',
          colorHeaderTitle: '#f8fafc',
          colorTextRightActionsItem: '#e2e8f0',
          heightLayoutHeader: 52,
        },
        sider: {
          colorMenuBackground: '#ffffff',
        },
        pageContainer: {
          paddingBlockPageContainerContent: 16,
          paddingInlinePageContainerContent: 20,
        },
      }}
      location={{ pathname: location.pathname }}
      route={{ path: '/admin', routes: ADMIN_ROUTES }}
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
      headerContentRender={() => (
        <Space size={8} align="center">
          <Tag color="gold" style={{ margin: 0 }}>
            平台管理空间
          </Tag>
        </Space>
      )}
      actionsRender={() => [
        <Button
          key="back-workspace"
          size="small"
          type="primary"
          ghost
          icon={<RollbackOutlined />}
          onClick={() => navigate('/workspace/overview')}
        >
          返回项目工作台
        </Button>,
      ]}
      avatarProps={{
        icon: <UserOutlined />,
        size: 'small',
        title: (
          <span style={{ color: '#f8fafc' }}>{user?.full_name || user?.username}</span>
        ),
        render: (_, dom) => (
          <Dropdown
            menu={{
              items: [
                {
                  key: 'workspace',
                  icon: <AppstoreOutlined />,
                  label: '切换到项目工作台',
                  onClick: () => navigate('/workspace/overview'),
                },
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
              <Avatar size="small" icon={<UserOutlined />} style={{ background: '#1d4ed8' }} />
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
