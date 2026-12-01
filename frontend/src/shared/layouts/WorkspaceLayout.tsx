/**
 * 普通项目工作台布局（/workspace/*）：
 * 聚焦项目级研发测试全流程，顶部提供项目切换器与管理员后台入口，与系统管理后台严格隔离。
 */
import {
  ApiOutlined,
  BarChartOutlined,
  BookOutlined,
  BranchesOutlined,
  BugOutlined,
  CheckSquareOutlined,
  ControlOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DesktopOutlined,
  ExperimentOutlined,
  LogoutOutlined,
  PartitionOutlined,
  ProjectOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { ProLayout } from '@ant-design/pro-components';
import { App, Avatar, Button, Dropdown, Select, Space, Tag } from 'antd';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '@/shared/auth/AuthContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const WORKSPACE_ROUTES = [
  { path: '/workspace/overview', name: '项目概览', icon: <DashboardOutlined /> },
  { path: '/workspace/projects', name: '项目配置', icon: <ProjectOutlined /> },
  { path: '/workspace/test-assets', name: '测试资产', icon: <CheckSquareOutlined /> },
  { path: '/workspace/test-plans', name: '套件与计划', icon: <ExperimentOutlined /> },
  { path: '/workspace/api-testing', name: '接口测试', icon: <ApiOutlined /> },
  { path: '/workspace/scenarios', name: '业务场景', icon: <PartitionOutlined /> },
  { path: '/workspace/web-testing', name: 'UI 自动化', icon: <DesktopOutlined /> },
  { path: '/workspace/data-factory', name: '数据工厂', icon: <DatabaseOutlined /> },
  { path: '/workspace/mocking', name: 'Mock 服务', icon: <ControlOutlined /> },
  { path: '/workspace/security-testing', name: '安全测试', icon: <SafetyCertificateOutlined /> },
  { path: '/workspace/pipelines', name: '本地流水线', icon: <BranchesOutlined /> },
  { path: '/workspace/defects', name: '缺陷管理', icon: <BugOutlined /> },
  { path: '/workspace/reports', name: '报告中心', icon: <BarChartOutlined /> },
  { path: '/workspace/knowledge', name: '知识库', icon: <BookOutlined /> },
  { path: '/workspace/agent-workbench', name: 'Agent 工作台', icon: <RobotOutlined /> },
  { path: '/workspace/recycle-bin', name: '回收站', icon: <DeleteOutlined /> },
];

export function WorkspaceLayout() {
  const { user, logout } = useAuth();
  const { projects, projectId, setProjectId, loading } = useWorkspace();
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
      title="AI-Test 工作台"
      layout="mix"
      fixSiderbar
      fixedHeader
      siderWidth={212}
      token={{
        header: {
          colorBgHeader: '#ffffff',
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
      route={{ path: '/workspace', routes: WORKSPACE_ROUTES }}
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
        <Space size={10} align="center">
          <Tag color="blue" style={{ margin: 0 }}>
            项目工作台
          </Tag>
          <Select
            size="small"
            loading={loading}
            placeholder="选择当前项目"
            value={projectId ?? undefined}
            onChange={(val) => setProjectId(val)}
            style={{ minWidth: 220 }}
            showSearch
            optionFilterProp="label"
            options={projects.map((p) => ({
              value: p.id,
              label: `${p.name} (${p.key})`,
            }))}
          />
        </Space>
      )}
      actionsRender={() =>
        user?.is_admin
          ? [
              <Button
                key="admin-switch"
                size="small"
                icon={<SettingOutlined />}
                onClick={() => navigate('/admin/users')}
              >
                系统管理后台
              </Button>,
            ]
          : []
      }
      avatarProps={{
        icon: <UserOutlined />,
        size: 'small',
        title: (
          <Space size={6}>
            <span>{user?.full_name || user?.username}</span>
            {user?.is_admin ? <Tag color="geekblue">管理员</Tag> : null}
          </Space>
        ),
        render: (_, dom) => (
          <Dropdown
            menu={{
              items: [
                ...(user?.is_admin
                  ? [
                      {
                        key: 'admin',
                        icon: <SettingOutlined />,
                        label: '进入系统管理后台',
                        onClick: () => navigate('/admin/users'),
                      },
                    ]
                  : []),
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
