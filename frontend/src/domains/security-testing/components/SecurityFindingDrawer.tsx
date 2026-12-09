/**
 * 安全漏洞发现详情、人工研判与复测验证抽屉组件。
 */
import { RedoOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Descriptions, Drawer, Space } from 'antd';
import { useState } from 'react';
import { securityTestingApi, type SecurityFindingRetestOut } from '../api/securityTestingApi';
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
  const [retestResult, setRetestResult] = useState<SecurityFindingRetestOut | null>(null);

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

  const retestFindingMutation = useMutation({
    mutationFn: (findingId: number) => securityTestingApi.retestFinding(projectId, findingId),
    onSuccess: (res) => {
      setRetestResult(res);
      message.success(res.still_present ? `复测完成（Run #${res.run.id}）：风险仍存在` : `复测完成（Run #${res.run.id}）：未再检出该风险`);
      onReviewed();
    },
    onError: (e) => message.error(getErrorMessage(e, '漏洞复测失败')),
  });

  const retestRunMutation = useMutation({
    mutationFn: (runId: number) => securityTestingApi.retestRun(projectId, runId),
    onSuccess: (run) => {
      message.success(`整次扫描复测完成（新 Run #${run.id} · ${run.status}）`);
      onReviewed();
    },
    onError: (e) => message.error(getErrorMessage(e, '整次扫描复测失败')),
  });

  return (
    <Drawer
      title={finding?.title ?? '漏洞详情与研判'}
      open={Boolean(finding)}
      onClose={() => { setRetestResult(null); onClose(); }}
      width={660}
    >
      {finding ? (
        <Space direction="vertical" style={{ width: '100%' }} size={14}>
          {retestResult ? (
            <Alert
              type={retestResult.still_present ? 'warning' : 'success'}
              showIcon
              message={retestResult.still_present ? `复测结论：风险仍存在（Run #${retestResult.run.id}）` : `复测结论：已验证修复（Run #${retestResult.run.id}）`}
              description={`修复判定：${retestResult.remediated ? '已修复' : '仍存在'} · 执行状态：${retestResult.run.status}`}
            />
          ) : null}
          <Descriptions bordered size="small" column={2}>
            <Descriptions.Item label="风险等级"><StatusTag value={finding.risk_level} /></Descriptions.Item>
            <Descriptions.Item label="CWE">{finding.cwe_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="关联扫描 Run">#{finding.run_id}</Descriptions.Item>
            <Descriptions.Item label="当前状态"><StatusTag value={finding.review_status} /></Descriptions.Item>
            <Descriptions.Item label="目标 URL" span={2}>{finding.url}</Descriptions.Item>
            <Descriptions.Item label="证据摘要" span={2}>{finding.evidence || '-'}</Descriptions.Item>
            <Descriptions.Item label="修复建议" span={2}>{finding.remediation || '-'}</Descriptions.Item>
          </Descriptions>
          <Space wrap>
            <Button type="primary" loading={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ id: finding.id, status: 'confirmed' })}>
              确认为有效漏洞
            </Button>
            <Button loading={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ id: finding.id, status: 'false_positive' })}>
              标记为误报
            </Button>
            <Button icon={<RedoOutlined />} loading={retestFindingMutation.isPending} onClick={() => retestFindingMutation.mutate(finding.id)}>
              复测该漏洞
            </Button>
            <Button icon={<RedoOutlined />} loading={retestRunMutation.isPending} onClick={() => retestRunMutation.mutate(finding.run_id)}>
              复测整次扫描 (#{finding.run_id})
            </Button>
          </Space>
        </Space>
      ) : null}
    </Drawer>
  );
}
