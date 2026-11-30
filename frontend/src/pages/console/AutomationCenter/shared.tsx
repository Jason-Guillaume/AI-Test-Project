/**
 * 自动化测试中心与项目集成的共用状态标签、平台名称格式化、代码提交核对展示和空项目提示。
 */
import { Alert, Space, Tag, Tooltip, Typography } from 'antd';
import { Link } from 'react-router-dom';
import type { CommitMatchStatus } from '@/features/automation/contracts';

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

/** 格式化流水线平台类型文案（业务友好命名，兼容历史已归档平台）。 */
export function providerLabel(providerType?: string | null, profile?: string | null): string {
  if (providerType === 'MCP') {
    return profile === 'custom' ? '兼容流水线平台' : 'Jenkins';
  }
  if (providerType === 'LOCAL') return '本地脚本';
  if (providerType === 'YUNXIAO') return '云效 Flow（已归档）';
  if (providerType === 'DAGU') return 'Dagu（已归档）';
  if (providerType === 'LEGACY') return '历史平台（已归档）';
  return providerType || '-';
}

/** 格式化代码仓库平台名称。 */
export function repoProviderLabel(provider?: string | null): string {
  if (provider === 'GIT_HTTP') return '通用 Git（HTTP）';
  if (provider === 'CODEUP') return '云效 Codeup';
  return provider || '-';
}

/** 截断提交 SHA 为 10 位短码以便界面展示。 */
export function shortSha(sha?: string | null): string {
  const cleaned = (sha || '').trim();
  if (!cleaned) return '';
  return cleaned.length > 10 ? cleaned.slice(0, 10) : cleaned;
}

/** 提交版本核对标签：区分一致、不一致警示与未回传。 */
export function CommitMatchTag({
  status,
  warning,
}: {
  status?: CommitMatchStatus | string | null;
  warning?: string | null;
}) {
  if (status === 'MATCHED') {
    return <Tag color="success">提交一致</Tag>;
  }
  if (status === 'MISMATCH') {
    return (
      <Tooltip title={warning || '实际检出提交与触发时解析的目标提交不一致'}>
        <Tag color="error">提交不一致</Tag>
      </Tooltip>
    );
  }
  if (status === 'UNREPORTED') {
    return (
      <Tooltip title={warning || '本次构建未回传实际检出的代码提交 SHA'}>
        <Tag color="warning">未回传</Tag>
      </Tooltip>
    );
  }
  return null;
}

/** 表格/详情中的代码提交追溯展示：区分目标 SHA、实际检出 SHA 与未回传/不一致提示。 */
export function CommitTraceSummary({
  expectedSha,
  actualSha,
  legacyCommit,
  matchStatus,
  warning,
  executionStatus,
}: {
  expectedSha?: string | null;
  actualSha?: string | null;
  legacyCommit?: string | null;
  matchStatus?: CommitMatchStatus | string | null;
  warning?: string | null;
  executionStatus?: string | null;
}) {
  const actual = (actualSha || legacyCommit || '').trim();
  const expected = (expectedSha || '').trim();
  const finished = ['SUCCESS', 'FAILED', 'CANCELLED', 'TIMEOUT'].includes(executionStatus || '');

  if (!actual && !expected) {
    if (finished || matchStatus === 'UNREPORTED') {
      return <Tag color="warning">未回传</Tag>;
    }
    return <Typography.Text type="secondary">-</Typography.Text>;
  }

  return (
    <Space direction="vertical" size={2}>
      <Space size={4} wrap>
        {actual ? (
          <Tooltip title={`实际检出 SHA：${actual}`}>
            <Typography.Text code>{shortSha(actual)}</Typography.Text>
          </Tooltip>
        ) : finished || matchStatus === 'UNREPORTED' ? (
          <Tag color="warning">实际：未回传</Tag>
        ) : (
          <Typography.Text type="secondary">待构建回传</Typography.Text>
        )}
        <CommitMatchTag status={matchStatus} warning={warning} />
      </Space>
      {expected && (
        <Tooltip title={`触发时解析的目标 SHA：${expected}`}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            目标：{shortSha(expected)}
          </Typography.Text>
        </Tooltip>
      )}
    </Space>
  );
}

/** 当前控制台没有选中业务项目时的提示。 */
export function ProjectRequired({ projectId }: { projectId: number | null }) {
  if (projectId) return null;
  return (
    <Alert
      type="info"
      showIcon
      style={{ marginBottom: 16 }}
      message="请先在顶部选择业务项目。代码仓库、流水线平台、自动化项目、历史运行和报告均按项目隔离。"
    />
  );
}

/** 进入 Allure 报告页的链接。 */
export function ReportLink({ reportId }: { reportId: number | null }) {
  if (!reportId) return <span>暂无报告</span>;
  return <Link to={`/console/automation-reports/${reportId}`}>查看 Allure 报告</Link>;
}
