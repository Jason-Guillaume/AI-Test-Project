/**
 * 批量知识摘要有界回填预览与任务进度弹窗（KC05 / KC11）：
 * 先执行零模型调用的预算预览（文档数/章节数/估算 Token/清单指纹），确认后提交后台任务并跟踪进度。
 */
import { ReloadOutlined, StopOutlined, ThunderboltOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, App, Button, Descriptions, Modal, Progress, Space, Switch, Tag, Typography,
} from 'antd';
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
        max_batch_documents: preview?.max_batch_documents ?? 20,
        force_regenerate: forceRegenerate,
        allow_extractive_fallback: true,
      }),
    onSuccess: (res) => {
      setJobId(res.job_id);
      message.success(`批量摘要任务 #${res.job_id} 已入队`);
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '提交批量摘要任务失败')),
  });

  const jobQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.summaryJob(projectId, jobId ?? 0),
    queryFn: () => knowledgeCenterApi.getSummaryJob(projectId, jobId!),
    enabled: Boolean(open && jobId),
    refetchInterval: (q) => (['queued', 'running', 'pending'].includes(q.state.data?.status ?? '') ? 2500 : false),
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
      width={620}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>关闭</Button>
          {!jobId && (
            <Button
              type="primary"
              icon={<ThunderboltOutlined />}
              disabled={!preview || preview.document_count === 0}
              loading={startMut.isPending}
              onClick={() => startMut.mutate()}
            >
              确认并启动回填任务
            </Button>
          )}
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" style={{ width: '100%' }} size={12}>
        <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
          <Typography.Text>
            回填范围：<Tag>{baseName || '项目全部知识库'}</Tag>
          </Typography.Text>
          <Space size={6}>
            <span>强制覆盖已有摘要</span>
            <Switch
              size="small"
              checked={forceRegenerate}
              disabled={Boolean(jobId) || previewMut.isPending}
              onChange={setForceRegenerate}
            />
          </Space>
        </Space>

        {previewMut.isPending && (
          <Alert type="info" showIcon message="正在统计待回填文档与预算估算（零模型调用）..." />
        )}

        {preview && (
          <>
            {preview.truncated_document_count > 0 && (
              <Alert
                type="warning"
                showIcon
                message={`本次批处理已按安全上限（${preview.max_batch_documents} 篇）截断，另有 ${preview.truncated_document_count} 篇文档可后续分批回填。`}
              />
            )}
            {preview.will_use_extractive_fallback && (
              <Alert
                type="warning"
                showIcon
                message="当前未配置可用 Chat 摘要模型，任务将回退为原文摘录模式（不会标注为 AI 总结）。"
              />
            )}
            {preview.warnings && preview.warnings.length > 0 && (
              <Alert type="warning" showIcon message={preview.warnings.join('；')} />
            )}
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="待处理文档数">{preview.document_count} 篇</Descriptions.Item>
              <Descriptions.Item label="涉及章节数">{preview.section_count} 节</Descriptions.Item>
              <Descriptions.Item label="估算输入 Token">{preview.estimated_input_tokens.toLocaleString()}</Descriptions.Item>
              <Descriptions.Item label="模型可用态">
                <Tag color={preview.model_available ? 'green' : 'orange'}>
                  {preview.model_available ? (preview.model_name || 'Chat 模型就绪') : '未配置模型'}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="输入清单指纹" span={2}>
                <Typography.Text code style={{ fontSize: 12 }}>
                  {preview.manifest_digest}
                </Typography.Text>
              </Descriptions.Item>
            </Descriptions>
          </>
        )}

        {job && (
          <div
            style={{
              padding: 12,
              borderRadius: 'var(--atp-radius-md)',
              background: 'var(--atp-subtle)',
              border: '1px solid var(--atp-border)',
            }}
          >
            <Space style={{ justifyContent: 'space-between', width: '100%' }}>
              <Typography.Text strong>任务 #{job.job_id} 状态：{job.status}</Typography.Text>
              <Typography.Text type="secondary">
                覆盖进度 {job.coverage_processed}/{job.coverage_total}
              </Typography.Text>
            </Space>
            <Progress percent={percent} style={{ marginTop: 6 }} />
            {job.error_message && (
              <Typography.Text type="danger" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
                {job.error_message}
              </Typography.Text>
            )}
            <Space style={{ marginTop: 8 }}>
              {['queued', 'running', 'pending'].includes(job.status) && (
                <Button size="small" danger icon={<StopOutlined />} loading={cancelMut.isPending} onClick={() => cancelMut.mutate()}>
                  取消任务
                </Button>
              )}
              {['failed', 'cancelled'].includes(job.status) && (
                <Button size="small" icon={<ReloadOutlined />} loading={retryMut.isPending} onClick={() => retryMut.mutate()}>
                  重试任务
                </Button>
              )}
            </Space>
          </div>
        )}
      </Space>
    </Modal>
  );
}
