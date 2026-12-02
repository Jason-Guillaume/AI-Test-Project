import {
  ApartmentOutlined,
  ApiOutlined,
  AuditOutlined,
  CloudServerOutlined,
  ClusterOutlined,
  DashboardOutlined,
  KeyOutlined,
  ProjectOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  ToolFilled,
  ToolOutlined,
} from '@ant-design/icons';
import { PlatformLayout } from './PlatformLayout';

const navigation = [
  {
    label: '平台治理',
    routes: [
      { path: '/admin/overview', name: '管理概览', icon: <DashboardOutlined /> },
      { path: '/admin/users', name: '用户管理', icon: <TeamOutlined /> },
      { path: '/admin/organizations', name: '组织管理', icon: <ApartmentOutlined /> },
      { path: '/admin/permissions', name: '权限与凭据', icon: <KeyOutlined /> },
    ],
  },
  {
    label: '项目治理',
    routes: [
      { path: '/admin/projects', name: '项目管理', icon: <ProjectOutlined /> },
      { path: '/admin/projects/members', name: '项目成员', icon: <TeamOutlined /> },
      { path: '/admin/projects/environments', name: '环境配置', icon: <ToolFilled /> },
      { path: '/admin/projects/credentials', name: '凭据管理', icon: <KeyOutlined /> },
      { path: '/admin/projects/targets', name: '授权目标', icon: <SafetyCertificateOutlined /> },
    ],
  },
  {
    label: 'AI 能力中心',
    routes: [
      { path: '/admin/teams', name: 'Agent 团队', icon: <ClusterOutlined /> },
      { path: '/admin/agents', name: 'Agent 管理', icon: <RobotOutlined /> },
      { path: '/admin/models', name: '模型管理', icon: <CloudServerOutlined /> },
      { path: '/admin/skills', name: 'Skill 管理', icon: <ThunderboltOutlined /> },
      { path: '/admin/tools', name: 'Tool 管理', icon: <ToolOutlined /> },
      { path: '/admin/mcp', name: 'MCP 管理', icon: <ApiOutlined /> },
    ],
  },
  {
    label: '系统治理',
    routes: [
      { path: '/admin/audit-logs', name: '审计日志', icon: <AuditOutlined /> },
      { path: '/admin/settings', name: '系统配置', icon: <SettingOutlined /> },
    ],
  },
];

export function AdminLayout() {
  return <PlatformLayout space="admin" navigation={navigation} />;
}
