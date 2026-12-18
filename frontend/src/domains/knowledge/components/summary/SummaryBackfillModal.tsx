/**
 * 批量知识摘要有界回填预览与任务进度弹窗（KC05 / K04 / K07 / K11）：
 * 区分授权范围总文档数（total_authorized）与本批上限（selected_count / batch_size / remaining_count），
 * 展示预算估算（Token、最大调用次数、费用未知态，严禁伪造 $0），确认后提交任务并跟踪进度。
 */
import { ReloadOutlined, StopOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, App, Button, Modal, Progress, Select, Space, Switch, Tag, Typography,
} from 'antd';
import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import type { KnowledgeBaseOut } from '@/domains/knowledge/api/knowledgeApi';
import {
  knowledgeCenterApi,
  type SummaryJobPreviewOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { SummaryBackfillPreviewCard } from '@/domains/knowledge/components/summary/SummaryBackfillPreviewCard';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

interface Props {
  projectId: number;
  baseId?: number;
  baseName?: string;
  bases?: KnowledgeBaseOut[];
  open: boolean;
  onClose: () => void;
}

const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);
const ACTIVE_STATUSES = new Set(['queued', 'running', 'pending']);

export function SummaryBackfillModal({ projectId, baseId, baseName, bases = [], open, onClose }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [selectedBaseId, setSelectedBaseId] = useState<number | undefined>(baseId);
  const [forceRegenerate, setForceRegenerate] = useState(false);
  const [preview, setPreview] = useState<SummaryJobPreviewOut>();
  const [jobId, setJobId] = useState<number>();
  const previewSeqRef = useRef(0);

  const effectiveBaseId = baseId ?? selectedBaseId;
  const effectiveBaseName = baseName ?? bases.find((b) => b.id === effectiveBaseId)?.name;

  const previewMut = useMutation({
    mutationFn: (targetBaseId: number) => {
      const seq = ++previewSeqRef.current;
      return knowledgeCenterApi
        .previewSummaryJob(projectId, { knowledge_base_id: targetBaseId, scope_type: 'base', max_batch_documents: 20 })
        .then((res) => ({ seq, res }));
    },
    onSuccess: ({ seq, res }) => { if (seq === previewSeqRef.current) setPreview(res); },
    onError: (e) => message.error(getErrorMessage(e, '获取回填预算预览失败')),
  });

  useEffect(() => {
    if (!open) {
      previewSeqRef.current += 1;
      setPreview(undefined);
      setJobId(undefined);
      return;
    }
    setSelectedBaseId(baseId);
  }, [open, baseId]);

  useEffect(() => {
    if (!open) return;
    setPreview(undefined);
    setJobId(undefined);
    if (effectiveBaseId) {
      previewMut.mutate(effectiveBaseId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, effectiveBaseId]);

  const startMut = useMutation({
    mutationFn: () => {
      if (!effectiveBaseId) return Promise.reject(new Error('请先选择具体知识库再启动批量摘要回填'));
      return knowledgeCenterApi.createSummaryJob(projectId, {
        knowledge_base_id: effectiveBaseId,
        scope_type: 'base',
        max_batch_documents: preview?.batch_size ?? preview?.max_batch_documents ?? 20,
        force_regenerate: forceRegenerate,
        allow_extractive_fallback: true,
        expected_manifest_digest: preview?.manifest_digest,
      });
    },
    onSuccess: (res) => {
      setJobId(res.job_id);
      message.success(`批量摘要任务 #${res.job_id} 已入队`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
    },
    onError: (e) => {
      if (axios.isAxiosError(e) && e.response?.status === 409 && effectiveBaseId) {
        message.warning('知识库成员范围已变化，正在刷新最新预览清单');
        setPreview(undefined);
        previewMut.mutate(effectiveBaseId);
        return;
      }
      message.error(getErrorMessage(e, '提交批量摘要任务失败'));
    },
  });

  const jobQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.summaryJob(projectId, jobId ?? 0),
    queryFn: () => knowledgeCenterApi.getSummaryJob(projectId, jobId!),
    enabled: Boolean(open && jobId),
    refetchInterval: (q) => {
      const status = q.state.data?.status ?? '';
      if (TERMINAL_STATUSES.has(status)) return false;
      return ACTIVE_STATUSES.has(status) ? 2500 : false;
    },
  });

  const cancelMut = useMutation({
    mutationFn: () => knowledgeCenterApi.cancelSummaryJob(projectId, jobId!),
    onSuccess: () => { message.success('已取消批量摘要任务'); void jobQuery.refetch(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const retryMut = useMutation({
    mutationFn: () => knowledgeCenterApi.retrySummaryJob(projectId, jobId!),
    onSuccess: (res) => { setJobId(res.job_id); message.success('已重新提交摘要任务'); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const continueMut = useMutation({
    mutationFn: () => knowledgeCenterApi.continueSummaryJob(projectId, jobId!),
    onSuccess: (res) => {
      setJobId(res.job_id);
      message.success(`已创建下一批续跑任务 #${res.job_id}`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '发起续跑任务失败')),
  });

  const selectedCount = preview ? (preview.selected_count ?? preview.document_count) : 0;
  const job = jobQuery.data;
  const percent = job
    ? job.coverage_total > 0
      ? Math.round((job.coverage_processed / job.coverage_total) * 100)
      : Math.round(job.progress ?? 0)
    : 0;

  return (
    <Modal
      title="批量知识摘要回填预览"
      open={open}
      width={660}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>关闭</Button>
          {!jobId && (
            <Button
              type="primary"
              icon={<ThunderboltOutlined />}
              disabled={!effectiveBaseId || previewMut.isPending || !preview || selectedCount === 0}
              loading={startMut.isPending}
              onClick={() => startMut.mutate()}
            >
              确认并启动本批回填
            </Button>
          )}
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
          {baseId ? (
            <Typography.Text>回填范围：<Tag>{effectiveBaseName || `知识库 #${baseId}`}</Tag></Typography.Text>
          ) : (
            <Space size={6}>
              <Typography.Text>选择知识库：</Typography.Text>
              <Select<number>
                size="small"
                style={{ minWidth: 220 }}
                placeholder="请先选择具体知识库"
                value={selectedBaseId}
                disabled={Boolean(jobId)}
                onChange={(val) => setSelectedBaseId(val)}
                options={bases.map((b) => ({ value: b.id, label: b.name }))}
              />
            </Space>
          )}
          <Space size={6}>
            <span>强制覆盖已有摘要</span>
            <Switch size="small" checked={forceRegenerate} disabled={Boolean(jobId) || previewMut.isPending} onChange={setForceRegenerate} />
          </Space>
        </Space>

        {!effectiveBaseId && (
          <Alert type="info" showIcon message="批量摘要回填需按具体知识库独立冻结模型与预算，请先在上方选择一个目标知识库。" />
        )}

        {previewMut.isPending && <Alert type="info" showIcon message="正在统计授权范围文档与预算估算（零模型调用）..." />}

        {preview && <SummaryBackfillPreviewCard preview={preview} />}

        {job && (
          <div style={{ padding: 12, borderRadius: 'var(--atp-radius-md)', background: 'var(--atp-subtle)', border: '1px solid var(--atp-border)' }}>
            <Space style={{ justifyContent: 'space-between', width: '100%' }}>
              <Typography.Text strong>任务 #{job.job_id} 状态：{job.status}</Typography.Text>
              <Typography.Text type="secondary">全量覆盖进度 {job.coverage_processed}/{job.coverage_total}</Typography.Text>
            </Space>
            <Progress percent={percent} style={{ marginTop: 6 }} />
            {job.error_message && (
              <Typography.Text type="danger" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>{job.error_message}</Typography.Text>
            )}
            <Space style={{ marginTop: 8 }}>
              {ACTIVE_STATUSES.has(job.status) && (
                <Button size="small" danger icon={<StopOutlined />} loading={cancelMut.isPending} onClick={() => cancelMut.mutate()}>取消任务</Button>
              )}
              {['failed', 'cancelled', 'timed_out'].includes(job.status) && (
                <Button size="small" icon={<ReloadOutlined />} loading={retryMut.isPending} onClick={() => retryMut.mutate()}>重试任务</Button>
              )}
              {job.status === 'succeeded' && Boolean((job.continuation as Record<string, unknown> | undefined)?.continuation_available) && (
                <Button size="small" type="primary" icon={<ThunderboltOutlined />} loading={continueMut.isPending} onClick={() => continueMut.mutate()}>
                  继续下一批（剩余 {String((job.continuation as Record<string, unknown>)?.remaining_count ?? '')} 篇）
                </Button>
              )}
            </Space>
          </div>
        )}
      </Space>
    </Modal>
  );
}
