/**
 * 测试用例版本对比与审核标签页组件：
 * 接入真实 /test-cases/{id}/revisions 与 /test-cases/{id}/diff，并通过 ArtifactDiff 呈现字段级差异。
 */
import { CheckOutlined, CloseOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Descriptions, Input, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { testManagementApi } from '../api/testManagementApi';
import type { TestCaseOut } from '@/shared/api/types';
import { ArtifactDiff } from '@/shared/artifacts/ArtifactDiff';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';
import { formatDateTime } from '@/shared/lib/formatters';

export interface TestCaseDiffTabProps {
  projectId: number;
  testCase: TestCaseOut;
  editedStepCount: number;
  reviewComment: string;
  reviewLoading: boolean;
  onReviewCommentChange: (value: string) => void;
  onReview: (status: 'approved' | 'rejected') => void;
}

export function TestCaseDiffTab({
  projectId,
  testCase,
  editedStepCount,
  reviewComment,
  reviewLoading,
  onReviewCommentChange,
  onReview,
}: TestCaseDiffTabProps) {
  const [fromVer, setFromVer] = useState<number>();
  const [toVer, setToVer] = useState<number>();

  const revisionsQuery = useQuery({
    queryKey: ['project', projectId, 'test-case-revisions', testCase.id, testCase.version],
    queryFn: () => testManagementApi.listCaseRevisions(projectId, testCase.id),
  });

  const revisions = useMemo(() => revisionsQuery.data ?? [], [revisionsQuery.data]);

  useEffect(() => {
    if (revisions.length >= 2) {
      setToVer(revisions[0].version);
      setFromVer(revisions[1].version);
    } else if (revisions.length === 1) {
      setFromVer(revisions[0].version);
      setToVer(revisions[0].version);
    }
  }, [revisions, testCase.id]);

  const diffQuery = useQuery({
    queryKey: ['project', projectId, 'test-case-diff', testCase.id, fromVer, toVer],
    queryFn: () => testManagementApi.diffCaseRevisions(projectId, testCase.id, fromVer!, toVer!),
    enabled: Boolean(fromVer && toVer && fromVer !== toVer),
  });

  const versionOptions = useMemo(
    () =>
      revisions.map((r) => ({
        value: r.version,
        label: `v${r.version} · ${r.change_note || '历史快照'} (${formatDateTime(r.created_at)})`,
      })),
    [revisions],
  );

  return (
    <Space direction="vertical" className="atp-full-width" size={14}>
      <Descriptions bordered size="small" column={2}>
        <Descriptions.Item label="当前入库版本">v{testCase.version}</Descriptions.Item>
        <Descriptions.Item label="保存后目标版本">v{testCase.version + 1}</Descriptions.Item>
        <Descriptions.Item label="当前步骤数">{testCase.steps.length} 步</Descriptions.Item>
        <Descriptions.Item label="编辑后步骤数">{editedStepCount} 步</Descriptions.Item>
      </Descriptions>

      {revisionsQuery.isError ? (
        <ErrorState error={revisionsQuery.error} onRetry={revisionsQuery.refetch} title="修订历史加载失败" />
      ) : revisionsQuery.isPending ? (
        <LoadingState tip="正在加载版本历史..." />
      ) : revisions.length < 2 ? (
        <EmptyState description="当前用例仅有 1 个历史版本，保存新版本后可在此对比任意历史字段差异。" />
      ) : (
        <Space direction="vertical" className="atp-full-width" size={10}>
          <Space wrap align="center">
            <Typography.Text strong>历史版本对比：</Typography.Text>
            <Select size="small" style={{ width: 250 }} value={fromVer} onChange={setFromVer} options={versionOptions} />
            <span>→</span>
            <Select size="small" style={{ width: 250 }} value={toVer} onChange={setToVer} options={versionOptions} />
            {diffQuery.data?.changed_fields?.length ? (
              <Tag color="blue">变更字段 {diffQuery.data.changed_fields.length} 项</Tag>
            ) : null}
          </Space>

          {fromVer === toVer ? (
            <Typography.Text type="secondary">请选择两个不同的版本号进行对比。</Typography.Text>
          ) : diffQuery.isError ? (
            <ErrorState error={diffQuery.error} onRetry={diffQuery.refetch} title="版本差异查询失败" />
          ) : diffQuery.isFetching ? (
            <LoadingState tip="正在计算字段差异..." />
          ) : diffQuery.data ? (
            <ArtifactDiff
              artifactType="test_case"
              beforeContent={diffQuery.data.from_snapshot ?? {}}
              afterContent={diffQuery.data.to_snapshot ?? {}}
              fromRevision={diffQuery.data.from_version}
              toRevision={diffQuery.data.to_version}
            />
          ) : null}
        </Space>
      )}

      <Input.TextArea
        rows={3}
        placeholder="输入用例审核意见..."
        value={reviewComment}
        onChange={(e) => onReviewCommentChange(e.target.value)}
      />
      <Space>
        <Button type="primary" icon={<CheckOutlined />} loading={reviewLoading} onClick={() => onReview('approved')}>
          审核通过
        </Button>
        <Button danger icon={<CloseOutlined />} loading={reviewLoading} onClick={() => onReview('rejected')}>
          驳回修改
        </Button>
      </Space>
    </Space>
  );
}
