import {
  ApiOutlined,
  BarChartOutlined,
  BookOutlined,
  BranchesOutlined,
  BugOutlined,
  CheckSquareOutlined,
  CodeOutlined,
  ControlOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DesktopOutlined,
  ExperimentOutlined,
  FileSearchOutlined,
  HistoryOutlined,
  InboxOutlined,
  PartitionOutlined,
  PlusCircleOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SettingOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons';
import { PlatformLayout } from './PlatformLayout';

const navigation = [
  {
    label: 'AI 工作台',
    routes: [
      { path: '/workspace/ai/new', name: 'AI 对话', icon: <PlusCircleOutlined /> },
      { path: '/workspace/ai/workbench', name: '协作工作台', icon: <RobotOutlined /> },
      { path: '/workspace/ai/tasks', name: '我的任务', icon: <UnorderedListOutlined /> },
      { path: '/workspace/ai/inbox', name: '待处理事项', icon: <InboxOutlined /> },
    ],
  },
  {
    label: '项目概览',
    routes: [
      { path: '/workspace/overview', name: '项目概览', icon: <DashboardOutlined /> },
    ],
  },
  {
    label: '测试资产',
    routes: [
      { path: '/workspace/requirements', name: '需求与测试点', icon: <FileSearchOutlined /> },
      { path: '/workspace/test-cases', name: '测试用例', icon: <CheckSquareOutlined /> },
      { path: '/workspace/test-plans', name: '套件与计划', icon: <ExperimentOutlined /> },
      { path: '/workspace/api-management', name: '接口管理', icon: <ApiOutlined /> },
      { path: '/workspace/scenarios', name: '业务场景', icon: <PartitionOutlined /> },
    ],
  },
  {
    label: '自动化测试',
    routes: [
      { path: '/workspace/api-testing', name: '接口测试', icon: <ApiOutlined /> },
      { path: '/workspace/web-testing', name: 'Web UI 自动化', icon: <DesktopOutlined /> },
      { path: '/workspace/scripts', name: '自动化脚本', icon: <CodeOutlined /> },
      { path: '/workspace/security-testing', name: '安全测试', icon: <SafetyCertificateOutlined /> },
    ],
  },
  {
    label: '测试工具与资源',
    routes: [
      { path: '/workspace/data-factory', name: '数据工厂', icon: <DatabaseOutlined /> },
      { path: '/workspace/mocking', name: 'Mock 服务', icon: <ControlOutlined /> },
      { path: '/workspace/knowledge', name: '知识库', icon: <BookOutlined /> },
    ],
  },
  {
    label: '执行中心',
    routes: [
      { path: '/workspace/pipelines', name: '本地流水线', icon: <BranchesOutlined /> },
      { path: '/workspace/execution-records', name: '执行记录', icon: <HistoryOutlined /> },
    ],
  },
  {
    label: '质量管理',
    routes: [
      { path: '/workspace/defects', name: '缺陷管理', icon: <BugOutlined /> },
      { path: '/workspace/reports', name: '测试报告', icon: <BarChartOutlined /> },
    ],
  },
  {
    label: '项目与维护',
    routes: [
      { path: '/workspace/settings', name: '项目设置', icon: <SettingOutlined /> },
      { path: '/workspace/recycle-bin', name: '回收站', icon: <DeleteOutlined /> },
    ],
  },
];

export function WorkspaceLayout() {
  return <PlatformLayout space="workspace" navigation={navigation} />;
}
