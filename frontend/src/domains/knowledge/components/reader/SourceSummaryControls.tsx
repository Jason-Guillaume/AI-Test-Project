/**
 * 摘要生成/取消/重试任务控制与乐观锁人工审核卡片（KC04 / KC08）。
 */
import {
  CheckOutlined, CloseOutlined, ReloadOutlined, StopOutlined, ThunderboltOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Progress, Space, Tag, Typography } from 'antd';
import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import {
  knowledgeCenterApi,
  type SummaryStatusBriefOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { REVIEW_STATUS_META } from '@/domains/knowledge/components/knowledgeLabels';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

interface Props {
  projectId: number;
  baseId?: number;
  documentId: number;
  sectionId?: number;
  currentSummary?: SummaryStatusBriefOut | null;
}

const TERMINAL_JOB_STATUSES = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);
const ACTIVE_JOB_STATUSES = new Set(['queued', 'running', 'pending']);

export function SourceSummaryControls({
  projectId,
  baseId,
  documentId,
  sectionId,
  currentSummary,
}: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const scopeKey = `${projectId}:${baseId ?? 'all'}:${documentId}:${sectionId ?? 'doc'}`;
  const scopeKeyRef = useRef(scopeKey);
  scopeKeyRef.current = scopeKey;
  const lastTerminalJobRef = useRef<string>('');
  const [reviewComment, setReviewComment] = useState('');
  const [scopedJob, setScopedJob] = useState<{ scopeKey: string; jobId: number }>();

  useEffect(() => {
    setScopedJob(undefined);
    setReviewComment('');
  }, [scopeKey]);

  const summariesQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.summaries(projectId, {
      scope_type: sectionId ? 'section' : 'document',
      document_id: documentId,
      section_id: sectionId,
    }),
    queryFn: () =>
      knowledgeCenterApi.listSummaries(projectId, {
        scope_type: sectionId ? 'section' : 'document',
        document_id: documentId,
        section_id: sectionId,
        page: 1,
        page_size: 5,
      }),
    enabled: Boolean(currentSummary?.summary_id),
  });

  const fullSummary = summariesQuery.data?.items.find((x) => x.id === currentSummary?.summary_id)
    ?? summariesQuery.data?.items[0];
  const activeJobId = scopedJob?.scopeKey === scopeKey ? scopedJob.jobId : undefined;
  const effectiveJobId = activeJobId ?? fullSummary?.job_id ?? undefined;

  const jobQuery = useQuery({
    queryKey: [...queryKeys.knowledgeCenter.summaryJob(projectId, effectiveJobId ?? 0), scopeKey],
    queryFn: () => knowledgeCenterApi.getSummaryJob(projectId, effectiveJobId!),
    enabled: Boolean(effectiveJobId),
    refetchInterval: (q) => {
      const status = q.state.data?.status ?? '';
      if (TERMINAL_JOB_STATUSES.has(status)) return false;
      return ACTIVE_JOB_STATUSES.has(status) ? 2500 : false;
    },
  });

  const refreshCenter = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
  };

  useEffect(() => {
    const j = jobQuery.data;
    if (!j || !TERMINAL_JOB_STATUSES.has(j.status)) return;
    const token = `${scopeKey}:${j.job_id}:${j.status}`;
    if (lastTerminalJobRef.current === token) return;
    lastTerminalJobRef.current = token;
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
  }, [jobQuery.data, projectId, scopeKey, queryClient]);

  const generateMut = useMutation({
    mutationFn: (originScopeKey: string) =>
      knowledgeCenterApi
        .createSummaryJob(projectId, {
          knowledge_base_id: baseId ?? null,
          scope_type: sectionId ? 'section' : 'document',
          document_id: documentId,
          section_id: sectionId ?? null,
          force_regenerate: true,
        })
        .then((job) => ({ job, originScopeKey })),
    onSuccess: ({ job, originScopeKey }) => {
      if (scopeKeyRef.current === originScopeKey) {
        setScopedJob({ scopeKey: originScopeKey, jobId: job.job_id });
      }
      message.success(`摘要任务 #${job.job_id} 已入队`);
      refreshCenter();
    },
    onError: (e) => message.error(getErrorMessage(e, '提交摘要任务失败')),
  });

  const cancelMut = useMutation({
    mutationFn: (p: { jobId: number; originScopeKey: string }) =>
      scopeKeyRef.current !== p.originScopeKey
        ? Promise.reject(new Error('当前阅读对象已切换，已阻止取消旧任务'))
        : knowledgeCenterApi.cancelSummaryJob(projectId, p.jobId),
    onSuccess: () => { message.success('摘要任务已取消'); refreshCenter(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const retryMut = useMutation({
    mutationFn: (p: { jobId: number; originScopeKey: string }) =>
      scopeKeyRef.current !== p.originScopeKey
        ? Promise.reject(new Error('当前阅读对象已切换，已阻止重试旧任务'))
        : knowledgeCenterApi.retrySummaryJob(projectId, p.jobId).then((job) => ({ job, originScopeKey: p.originScopeKey })),
    onSuccess: ({ job, originScopeKey }) => {
      if (scopeKeyRef.current === originScopeKey) setScopedJob({ scopeKey: originScopeKey, jobId: job.job_id });
      message.success('已重新提交摘要任务');
      refreshCenter();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const reviewMut = useMutation({
    mutationFn: (decision: 'approved' | 'rejected') =>
      knowledgeCenterApi.reviewSummary(projectId, currentSummary!.summary_id!, {
        decision,
        comment: reviewComment.trim(),
        expected_review_revision: fullSummary?.review_revision ?? 1,
      }),
    onSuccess: (updated) => {
      message.success(updated.review_status === 'approved' ? '已审核通过该摘要修订' : '已驳回该摘要修订');
      setReviewComment('');
      refreshCenter();
    },
    onError: (e) => {
      if (axios.isAxiosError(e) && e.response?.status === 409) {
        message.warning('该摘要已被他人审核更新，已自动刷新最新修订');
        refreshCenter();
        void summariesQuery.refetch();
        return;
      }
      message.error(getErrorMessage(e, '审核提交失败'));
    },
  });

  const job = jobQuery.data;
  const jobPercent = job
    ? job.coverage_total > 0
      ? Math.round((job.coverage_processed / job.coverage_total) * 100)
      : Math.round(job.progress ?? 0)
    : 0;
  const reviewMeta = currentSummary
    ? REVIEW_STATUS_META[currentSummary.review_status as keyof typeof REVIEW_STATUS_META]
    : undefined;

  return (
    <>
      <Card size="small" title="AI 摘要生成与任务控制">
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          <Button
            type="primary"
            size="small"
            icon={<ThunderboltOutlined />}
            loading={generateMut.isPending}
            onClick={() => generateMut.mutate(scopeKey)}
            block
          >
            {sectionId ? '生成/更新当前章节总结' : '生成/更新当前文档总结'}
          </Button>
          {job && effectiveJobId === job.job_id && (
            <div style={{ padding: 8, borderRadius: 'var(--atp-radius-sm)', background: 'var(--atp-subtle)' }}>
              <Space style={{ justifyContent: 'space-between', width: '100%' }}>
                <Typography.Text style={{ fontSize: 12 }}>任务 #{job.job_id} ({job.status})</Typography.Text>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{job.coverage_processed}/{job.coverage_total}</Typography.Text>
              </Space>
              <Progress percent={jobPercent} size="small" />
              <Space size={6} style={{ marginTop: 4 }}>
                {ACTIVE_JOB_STATUSES.has(job.status) && (
                  <Button size="small" danger icon={<StopOutlined />} loading={cancelMut.isPending} onClick={() => cancelMut.mutate({ jobId: job.job_id, originScopeKey: scopeKey })}>
                    取消
                  </Button>
                )}
                {['failed', 'cancelled', 'timed_out'].includes(job.status) && (
                  <Button size="small" icon={<ReloadOutlined />} loading={retryMut.isPending} onClick={() => retryMut.mutate({ jobId: job.job_id, originScopeKey: scopeKey })}>
                    重试
                  </Button>
                )}
              </Space>
            </div>
          )}
        </Space>
      </Card>

      {currentSummary?.summary_id && (
        <Card
          size="small"
          title="摘要人工审核"
          extra={
            <Tag color={reviewMeta?.color}>
              {reviewMeta?.label ?? currentSummary.review_status} (v{fullSummary?.review_revision ?? 1})
            </Tag>
          }
        >
          <Space direction="vertical" style={{ width: '100%' }} size={8}>
            <Input.TextArea
              rows={2}
              size="small"
              placeholder="可选：填写审核意见或驳回原因..."
              value={reviewComment}
              onChange={(e) => setReviewComment(e.target.value)}
            />
            <Space>
              <Button size="small" type="primary" icon={<CheckOutlined />} loading={reviewMut.isPending} onClick={() => reviewMut.mutate('approved')}>
                审核通过
              </Button>
              <Button size="small" danger icon={<CloseOutlined />} loading={reviewMut.isPending} onClick={() => reviewMut.mutate('rejected')}>
                驳回
              </Button>
            </Space>
          </Space>
        </Card>
      )}
    </>
  );
}
