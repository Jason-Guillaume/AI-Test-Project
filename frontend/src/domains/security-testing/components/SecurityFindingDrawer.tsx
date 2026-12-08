/**
 * 安全漏洞发现详情与人工研判抽屉组件。
 */
import { useMutation } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, Space } from 'antd';
import { securityTestingApi } from '../api/securityTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { SecurityFindingOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';

export function SecurityFindingDrawer({
  projectId,
  finding,
  onClose,
  onReviewed,
}: {
  projectId: number;
  finding: SecurityFindingOut | null;
  onClose: () => void;
  onReviewed: () => void;
}) {
  const { message } = App.useApp();

  const reviewMutation = useMutation({
    mutationFn: ({ id, status }: { id: number; status: string }) =>
      securityTestingApi.reviewFinding(projectId, id, status),
    onSuccess: () => {
      message.success('漏洞研判状态已更新');
      onReviewed();
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Drawer title={finding?.title ?? '漏洞详情与研判'} open={Boolean(finding)} onClose={onClose} width={640}>
      {finding ? (
        <Space direction="vertical" style={{ width: '100%' }} size={14}>
          <Descriptions bordered size="small" column={2}>
            <Descriptions.Item label="风险等级"><StatusTag value={finding.risk_level} /></Descriptions.Item>
            <Descriptions.Item label="CWE">{finding.cwe_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="目标 URL" span={2}>{finding.url}</Descriptions.Item>
            <Descriptions.Item label="证据摘要" span={2}>{finding.evidence || '-'}</Descriptions.Item>
            <Descriptions.Item label="修复建议" span={2}>{finding.remediation || '-'}</Descriptions.Item>
          </Descriptions>
          <Space>
            <Button
              type="primary"
              loading={reviewMutation.isPending}
              onClick={() => reviewMutation.mutate({ id: finding.id, status: 'confirmed' })}
            >
              确认为有效漏洞
            </Button>
            <Button
              loading={reviewMutation.isPending}
              onClick={() => reviewMutation.mutate({ id: finding.id, status: 'false_positive' })}
            >
              标记为误报
            </Button>
          </Space>
        </Space>
      ) : null}
    </Drawer>
  );
}
