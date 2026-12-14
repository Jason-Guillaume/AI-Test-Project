/**
 * 批量知识摘要有界回填预览与任务进度弹窗（KC05 / K04 / K07 / K11）：
 * 区分授权范围总文档数（total_authorized）与本批上限（selected_count / batch_size / remaining_count），
 * 展示预算估算（Token、最大调用次数、费用未知态，严禁伪造 $0），确认后提交任务并跟踪进度。
 */
import { ReloadOutlined, StopOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, App, Button, Descriptions, Modal, Progress, Space, Switch, Tag, Typography,
} from 'antd';
import axios from 'axios';
import { useEffect, useState } from 'react';
import {
  knowledgeCenterApi,
  type SummaryJobPreviewOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';

interface Props {
  projectId: number;
  baseId?: number;
  baseName?: string;
  open: boolean;
  onClose: () => void;
}

interface BudgetPlanInfo {
  planned_calls?: number; max_calls_with_retries?: number; estimated_input_tokens?: number;
  cost_known?: boolean; estimated_cost_usd?: number | null; limits?: { max_calls?: number };
}

const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'cancelled', 'timed_out']);
const ACTIVE_STATUSES = new Set(['queued', 'running', 'pending']);

export function SummaryBackfillModal({ projectId, baseId, baseName, open, onClose }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [forceRegenerate, setForceRegenerate] = useState(false);
  const [preview, setPreview] = useState<SummaryJobPreviewOut>();
  const [jobId, setJobId] = useState<number>();

  const previewMut = useMutation({
    mutationFn: () =>
      knowledgeCenterApi.previewSummaryJob(projectId, {
        knowledge_base_id: baseId ?? null,
        scope_type: 'base',
        max_batch_documents: 20,
      }),
    onSuccess: (res) => setPreview(res),
    onError: (e) => message.error(getErrorMessage(e, '获取回填预算预览失败')),
  });

  useEffect(() => {
    if (open) {
      setJobId(undefined);
      previewMut.mutate();
    } else {
      setPreview(undefined);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, baseId]);

  const startMut = useMutation({
    mutationFn: () =>
      knowledgeCenterApi.createSummaryJob(projectId, {
        knowledge_base_id: baseId ?? null,
        scope_type: 'base',
        max_batch_documents: preview?.batch_size ?? preview?.max_batch_documents ?? 20,
        force_regenerate: forceRegenerate,
        allow_extractive_fallback: true,
        expected_manifest_digest: preview?.manifest_digest,
      }),
    onSuccess: (res) => {
      setJobId(res.job_id);
      message.success(`批量摘要任务 #${res.job_id} 已入队`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
    },
    onError: (e) => {
      if (axios.isAxiosError(e) && e.response?.status === 409) {
        message.warning('知识库成员范围已变化，正在刷新最新预览清单');
        previewMut.mutate();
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
  const batchSize = preview ? (preview.batch_size ?? preview.max_batch_documents) : 20;
  const totalAuthorized = preview
    ? (preview.total_authorized || selectedCount + (preview.truncated_document_count ?? 0)) : 0;
  const remainingCount = preview ? (preview.remaining_count ?? Math.max(0, totalAuthorized - selectedCount)) : 0;
  const budget = preview?.budget_plan as BudgetPlanInfo | undefined;
  const estInputTokens = budget?.estimated_input_tokens ?? preview?.estimated_input_tokens ?? 0;
  const maxCalls = budget?.limits?.max_calls ?? budget?.max_calls_with_retries ?? budget?.planned_calls;
  const costKnown = budget?.cost_known === true && typeof budget.estimated_cost_usd === 'number';
  const costLabel = costKnown ? `$${budget!.estimated_cost_usd!.toFixed(4)}` : '费用未知';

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
              disabled={!preview || selectedCount === 0}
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
          <Typography.Text>回填范围：<Tag>{baseName || '项目全部知识库'}</Tag></Typography.Text>
          <Space size={6}>
            <span>强制覆盖已有摘要</span>
            <Switch size="small" checked={forceRegenerate} disabled={Boolean(jobId) || previewMut.isPending} onChange={setForceRegenerate} />
          </Space>
        </Space>

        {previewMut.isPending && <Alert type="info" showIcon message="正在统计授权范围文档与预算估算（零模型调用）..." />}

        {preview && (
          <>
            {remainingCount > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`授权范围共 ${totalAuthorized} 篇文档，本批仅选中 ${selectedCount} 篇（单批上限 ${batchSize} 篇），剩余 ${remainingCount} 篇需后续分批续跑；本批完成不代表全量覆盖。`}
              />
            )}
            {preview.will_use_extractive_fallback && (
              <Alert type="warning" showIcon message="当前未配置可用 Chat 摘要模型，任务将回退为原文摘录模式（不会标注为 AI 总结）。" />
            )}
            {preview.warnings && preview.warnings.length > 0 && (
              <Alert type="warning" showIcon message={preview.warnings.join('；')} />
            )}
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="授权范围总文档数">{totalAuthorized} 篇</Descriptions.Item>
              <Descriptions.Item label="本批选中 / 单批上限">{selectedCount} / {batchSize} 篇</Descriptions.Item>
              <Descriptions.Item label="剩余待续批文档">
                {remainingCount} 篇 {remainingCount > 0 && <Tag color="orange">需分批</Tag>}
              </Descriptions.Item>
              <Descriptions.Item label="涉及章节数">{preview.section_count} 节</Descriptions.Item>
              <Descriptions.Item label="估算输入 Token">{estInputTokens.toLocaleString()}</Descriptions.Item>
              <Descriptions.Item label="调用次数预算">
                {maxCalls !== undefined ? `计划 ${budget?.planned_calls ?? '-'} 次 / 上限 ${maxCalls} 次` : '按批次策略控制'}
              </Descriptions.Item>
              <Descriptions.Item label="估算费用">
                <Tag color={costKnown ? 'blue' : 'default'}>{costLabel}</Tag>
              </Descriptions.Item>
              <Descriptions.Item label="模型可用态">
                <Tag color={preview.model_available ? 'green' : 'orange'}>
                  {preview.model_available ? (preview.model_name || 'Chat 模型就绪') : '未配置模型'}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="输入清单指纹" span={2}>
                <Typography.Text code style={{ fontSize: 12 }}>{preview.manifest_digest}</Typography.Text>
              </Descriptions.Item>
            </Descriptions>
          </>
        )}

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
