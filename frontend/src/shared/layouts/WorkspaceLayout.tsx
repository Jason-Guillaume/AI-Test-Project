import {
  ApiOutlined,
  BarChartOutlined,
  BookOutlined,
  BranchesOutlined,
  BugOutlined,
  CheckSquareOutlined,
  ControlOutlined,
  CodeOutlined,
  HistoryOutlined,
  DashboardOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DesktopOutlined,
  ExperimentOutlined,
  PartitionOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { PlatformLayout } from './PlatformLayout';

const navigation = [
  { label: '工作空间', routes: [
    { path: '/workspace/overview', name: '项目概览', icon: <DashboardOutlined /> },
  ] },
  { label: '测试管理', routes: [
    { path: '/workspace/test-assets', name: '测试资产', icon: <CheckSquareOutlined /> },
    { path: '/workspace/test-plans', name: '套件与计划', icon: <ExperimentOutlined /> },
    { path: '/workspace/scenarios', name: '业务场景', icon: <PartitionOutlined /> },
  ] },
  { label: '自动化测试', routes: [
    { path: '/workspace/api-testing', name: '接口测试', icon: <ApiOutlined /> },
    { path: '/workspace/web-testing', name: 'UI 自动化', icon: <DesktopOutlined /> },
    { path: '/workspace/scripts', name: '自动化脚本', icon: <CodeOutlined /> },
  ] },
  { label: '测试工具', routes: [
    { path: '/workspace/data-factory', name: '数据工厂', icon: <DatabaseOutlined /> },
    { path: '/workspace/mocking', name: 'Mock 服务', icon: <ControlOutlined /> },
    { path: '/workspace/security-testing', name: '安全测试', icon: <SafetyCertificateOutlined /> },
  ] },
  { label: '执行中心', routes: [
    { path: '/workspace/pipelines', name: '本地流水线', icon: <BranchesOutlined /> },
    { path: '/workspace/execution-records', name: '执行记录', icon: <HistoryOutlined /> },
    { path: '/workspace/reports', name: '报告中心', icon: <BarChartOutlined /> },
  ] },
  { label: '质量管理', routes: [
    { path: '/workspace/defects', name: '缺陷管理', icon: <BugOutlined /> },
  ] },
  { label: 'AI 工作空间', routes: [
    { path: '/workspace/agent-workbench', name: 'Agent 工作台', icon: <RobotOutlined /> },
    { path: '/workspace/knowledge', name: '知识库', icon: <BookOutlined /> },
  ] },
  { label: '其他', routes: [
    { path: '/workspace/recycle-bin', name: '回收站', icon: <DeleteOutlined /> },
  ] },
];

export function WorkspaceLayout() {
  return <PlatformLayout space="workspace" navigation={navigation} />;
}
