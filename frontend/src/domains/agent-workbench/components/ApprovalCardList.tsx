/**
 * Agent 高风险工具人工审批卡片列表：展示待审批工具名、参数摘要与批准/驳回操作。
 */
import { CheckOutlined, CloseOutlined, SafetyOutlined } from '@ant-design/icons';
import { Button, Card, Space, Tag, Typography } from 'antd';
import type { ApprovalOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

export function ApprovalCardList({
  approvals,
  loading,
  onDecide,
}: {
  approvals: ApprovalOut[];
  loading: boolean;
  onDecide: (approvalId: number, approve: boolean) => void;
}) {
  if (approvals.length === 0) {
    return <Typography.Text type="secondary" style={{ fontSize: 12 }}>当前无高风险工具待审批项</Typography.Text>;
  }

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      {approvals.map((item) => (
        <Card
          key={item.id}
          size="small"
          styles={{ body: { padding: 10 } }}
          style={{ borderColor: item.status === 'pending' ? 'var(--atp-warning)' : 'var(--atp-border)' }}
        >
          <Space direction="vertical" style={{ width: '100%' }} size={6}>
            <Space style={{ justifyContent: 'space-between', width: '100%' }}>
              <Space size={6}>
                <SafetyOutlined style={{ color: 'var(--atp-warning)' }} />
                <Tag color="blue">{item.tool_name}</Tag>
              </Space>
              <StatusTag value={item.status} />
            </Space>
            <Typography.Text style={{ fontSize: 12.5 }}>{item.operation_summary}</Typography.Text>
            <pre
              style={{
                margin: 0,
                padding: 6,
                background: 'var(--atp-subtle)',
                borderRadius: 4,
                fontSize: 11,
                maxHeight: 90,
                overflow: 'auto',
              }}
            >
              {safeJsonStringify(item.actual_args)}
            </pre>
            <Typography.Text type="secondary" style={{ fontSize: 11 }}>
              截止时间：{formatDateTime(item.expires_at)}
            </Typography.Text>
            {item.status === 'pending' ? (
              <Space>
                <Button
                  size="small"
                  type="primary"
                  icon={<CheckOutlined />}
                  loading={loading}
                  onClick={() => onDecide(item.id, true)}
                >
                  批准执行
                </Button>
                <Button
                  size="small"
                  danger
                  icon={<CloseOutlined />}
                  loading={loading}
                  onClick={() => onDecide(item.id, false)}
                >
                  拒绝
                </Button>
              </Space>
            ) : null}
          </Space>
        </Card>
      ))}
    </Space>
  );
}
