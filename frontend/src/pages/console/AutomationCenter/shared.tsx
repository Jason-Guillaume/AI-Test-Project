/**
 * 自动化测试中心页面的共用状态标签、平台名称格式化和空项目提示。
 */
import { Alert, Tag } from 'antd';
import { Link } from 'react-router-dom';

const STATUS_COLOR: Record<string, string> = {
  PENDING: 'default',
  RUNNING: 'processing',
  SUCCESS: 'success',
  FAILED: 'error',
  CANCELLED: 'warning',
  TIMEOUT: 'orange',
  UNVERIFIED: 'gold',
};

const STATUS_LABEL: Record<string, string> = {
  PENDING: '等待中',
  RUNNING: '执行中',
  SUCCESS: '成功',
  FAILED: '失败',
  CANCELLED: '已取消',
  TIMEOUT: '超时',
  UNVERIFIED: '待核对',
};

/** 执行状态标签。未知状态原样显示。 */
export function StatusTag({ status }: { status?: string | null }) {
  if (!status) return <span>-</span>;
  return <Tag color={STATUS_COLOR[status] || 'default'}>{STATUS_LABEL[status] || status}</Tag>;
}

/** 格式化执行平台名称，区分当前 MCP 连接与已归档历史平台。 */
export function providerLabel(providerType?: string | null, profile?: string | null): string {
  if (providerType === 'MCP') {
    return profile === 'custom' ? '自定义 MCP' : 'Jenkins MCP';
  }
  if (providerType === 'YUNXIAO') return '云效 Flow（已归档）';
  if (providerType === 'DAGU') return 'Dagu（已归档）';
  if (providerType === 'LEGACY') return '历史平台（已归档）';
  return providerType || '-';
}

/** 当前控制台没有选中业务项目时的提示。 */
export function ProjectRequired({ projectId }: { projectId: number | null }) {
  if (projectId) return null;
  return (
    <Alert
      type="info"
      showIcon
      style={{ marginBottom: 16 }}
      message="请先在顶部选择业务项目。流水线 MCP 连接、自动化项目、历史运行和报告均按项目隔离。"
    />
  );
}

/** 进入 Allure 报告页的链接。 */
export function ReportLink({ reportId }: { reportId: number | null }) {
  if (!reportId) return <span>暂无报告</span>;
  return <Link to={`/console/automation-reports/${reportId}`}>查看 Allure 报告</Link>;
}
