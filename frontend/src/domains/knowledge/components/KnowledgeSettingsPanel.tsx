/**
 * 知识库配置面板（模型健康与覆盖度、Embedding/Rerank/Summary 独立模型绑定、分块/检索策略与安全代际重建）。
 */
import { EyeOutlined, ReloadOutlined, SaveOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert, App, Button, Card, Col, Collapse, Descriptions, Form, InputNumber,
  Progress, Row, Select, Space, Switch, Tag, Typography,
} from 'antd';
import { useEffect, useState } from 'react';
import {
  knowledgeApi,
  type ChunkPreviewResponse,
  type KnowledgeBaseOut,
  type RebuildPreviewOut,
} from '@/domains/knowledge/api/knowledgeApi';
import { knowledgeCenterApi } from '@/domains/knowledge/api/knowledgeCenterApi';
import { KnowledgeModelBindingCard } from '@/domains/knowledge/components/KnowledgeModelBindingCard';
import { KnowledgeRebuildPreviewModals } from '@/domains/knowledge/components/KnowledgeRebuildPreviewModals';
import { getErrorMessage } from '@/shared/api/httpClient';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';

interface Props {
  projectId: number;
  base?: KnowledgeBaseOut;
  canEdit: boolean;
}

const SOURCE_LABEL: Record<string, string> = {
  kb: '知识库显式绑定', org_default: '继承组织默认', override: '请求覆盖', unavailable: '未配置（仅关键词）',
};

export function KnowledgeSettingsPanel({ projectId, base, canEdit }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewText, setPreviewText] = useState('# 订单退款规范\n\n用户申请退款后须在 3 个工作日内原路退回。\n\n| 渠道 | 时效 |\n| --- | --- |\n| 微信支付 | 24小时 |');
  const [previewResult, setPreviewResult] = useState<ChunkPreviewResponse>();
  const [rebuildPreview, setRebuildPreview] = useState<RebuildPreviewOut>();
  const [probeBanner, setProbeBanner] = useState<{ ok: boolean; text: string }>();

  const healthQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-health', base?.id],
    queryFn: () => knowledgeApi.getBaseHealth(projectId, base!.id),
    enabled: Boolean(base?.id),
  });
  const modelsQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-models'],
    queryFn: () => knowledgeApi.listKnowledgeModels(projectId),
  });
  const chatModelsQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-models', 'chat'],
    queryFn: () => knowledgeCenterApi.listChatModels(projectId),
  });

  useEffect(() => {
    if (!base) return;
    const baseExtra = base as KnowledgeBaseOut & { summary_model_id?: number | null; summary_config_json?: Record<string, unknown> };
    const rc = (base.retrieval_config_json ?? {}) as Record<string, unknown>;
    const cc = (base.chunking_config_json ?? {}) as Record<string, unknown>;
    const sc = (baseExtra.summary_config_json ?? {}) as Record<string, unknown>;
    form.setFieldsValue({
      embedding_model_id: base.embedding_model_id ?? null, rerank_model_id: base.rerank_model_id ?? null,
      summary_model_id: baseExtra.summary_model_id ?? null, auto_summarize: Boolean(sc.auto_summarize ?? false),
      chunk_strategy: cc.strategy ?? 'docling_hybrid', chunk_unit: cc.unit ?? 'chars',
      chunk_max_size: cc.max_size ?? rc.chunk_size ?? 600, chunk_overlap: cc.overlap ?? rc.chunk_overlap ?? 80,
      max_embedding_tokens: cc.max_embedding_tokens ?? 512, include_metadata_prefix: cc.include_metadata_prefix ?? true,
      retrieval_mode: rc.retrieval_mode ?? 'hybrid', top_k: rc.top_k ?? 5,
      rerank_enabled: Boolean(rc.rerank_enabled), rerank_failure_policy: rc.rerank_failure_policy ?? 'degrade',
      vector_weight: rc.vector_weight ?? 0.6, keyword_weight: rc.keyword_weight ?? 0.4, rrf_k: rc.rrf_k ?? 60,
      candidate_k: rc.candidate_k ?? 20, score_threshold: rc.score_threshold ?? 0, max_chunks_per_document: rc.max_chunks_per_document ?? 3,
    });
  }, [base, form]);

  const buildChunkConfig = (v: Record<string, unknown>) => ({
    strategy: (v.chunk_strategy ?? 'docling_hybrid') as 'docling_hybrid' | 'structure_aware' | 'semantic_optional',
    unit: (v.chunk_unit ?? 'chars') as 'tokens' | 'chars',
    max_size: Number(v.chunk_max_size ?? 600),
    overlap: Number(v.chunk_overlap ?? 80),
    max_embedding_tokens: Number(v.max_embedding_tokens ?? 512),
    tokenizer_name: 'cl100k_base',
    include_metadata_prefix: Boolean(v.include_metadata_prefix ?? true),
  });

  const saveMut = useMutation({
    mutationFn: (v: Record<string, unknown>) =>
      knowledgeCenterApi.patchBaseWithSummary(projectId, base!.id, {
        embedding_model_id: (v.embedding_model_id as number | null) ?? null,
        rerank_model_id: (v.rerank_model_id as number | null) ?? null,
        summary_model_id: (v.summary_model_id as number | null) ?? null,
        summary_config: {
          auto_summarize: Boolean(v.auto_summarize ?? false),
          prompt_version: 'kc-summary-v1',
          max_batch_documents: 20,
          max_input_tokens: 6000,
          max_output_tokens: 1500,
          timeout_seconds: 45,
          max_retries: 1,
        },
        chunking_config: buildChunkConfig(v),
        retrieval_config: {
          chunk_size: Number(v.chunk_max_size ?? 600), chunk_overlap: Number(v.chunk_overlap ?? 80),
          retrieval_mode: (v.retrieval_mode ?? 'hybrid') as 'hybrid' | 'keyword_only' | 'vector_only',
          vector_weight: Number(v.vector_weight ?? 0.6), keyword_weight: Number(v.keyword_weight ?? 0.4),
          rrf_k: Number(v.rrf_k ?? 60), top_k: Number(v.top_k ?? 5), candidate_k: Number(v.candidate_k ?? 20),
          score_threshold: Number(v.score_threshold ?? 0), keyword_strategy: 'hybrid_fts_trgm',
          rerank_enabled: Boolean(v.rerank_enabled), rerank_top_n: 10,
          rerank_failure_policy: (v.rerank_failure_policy ?? 'degrade') as 'degrade' | 'strict',
          deduplicate_by_document: false, max_chunks_per_document: Number(v.max_chunks_per_document ?? 3),
          embedding_dim: base?.active_embedding_dim ?? 256,
          use_summary_routing: Boolean(v.use_summary_routing ?? base?.retrieval_config_json?.use_summary_routing ?? false),
          summary_trust_policy: (v.summary_trust_policy ?? base?.retrieval_config_json?.summary_trust_policy ?? 'approved_only') as 'approved_only' | 'verified_or_approved',
        },
      }),
    onSuccess: (updated) => {
      message.success(updated.rebuild_required ? '配置已保存（模型或分块已变更，请确认执行安全重建）' : '知识库配置已保存');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-bases'] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health', base?.id] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const testModelMut = useMutation({
    mutationFn: (modelId: number) => knowledgeApi.testKnowledgeModel(projectId, modelId),
    onSuccess: (res) => {
      const ok = Boolean(res.ok);
      const text = String(res.detail || (ok ? '探针测试通过' : '探针测试失败'));
      setProbeBanner({ ok, text });
      if (ok) message.success(text); else message.error(text);
    },
    onError: (e) => message.error(getErrorMessage(e, '模型连通性测试失败')),
  });

  const previewChunkMut = useMutation({
    mutationFn: () => knowledgeApi.previewChunking(projectId, base!.id, {
      title: '分块策略预览样本', content: previewText, source_type: 'markdown', chunking_config: buildChunkConfig(form.getFieldsValue()),
    }),
    onSuccess: (res) => setPreviewResult(res),
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const previewRebuildMut = useMutation({
    mutationFn: () => knowledgeApi.previewRebuild(projectId, base!.id),
    onSuccess: (res) => setRebuildPreview(res),
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const startRebuildMut = useMutation({
    mutationFn: () => knowledgeApi.startRebuild(projectId, base!.id, {
      confirmed: true, force_reembed: true, backfill_only: false, batch_size: 10, run_sync: false,
    }),
    onSuccess: (res) => {
      message.success(res.message); setRebuildPreview(undefined);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health', base?.id] });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-bases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!base) return <EmptyState description="请先在顶部选择一个具体知识库查看或编辑配置" />;
  if (healthQuery.isError) return <ErrorState error={healthQuery.error} onRetry={healthQuery.refetch} />;

  const health = healthQuery.data;
  const embModels = (modelsQuery.data ?? []).filter((m) => m.model_kind === 'embedding');
  const rrModels = (modelsQuery.data ?? []).filter((m) => m.model_kind === 'rerank');
  const chatModels = (chatModelsQuery.data ?? []).filter((m) => m.model_kind === 'chat');

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      {health?.rebuild_required && (
        <Alert
          type="warning" showIcon message="当前知识库需要执行安全代际重建" description={health.rebuild_reason}
          action={canEdit ? <Button size="small" type="primary" icon={<ReloadOutlined />} loading={previewRebuildMut.isPending} onClick={() => previewRebuildMut.mutate()}>预览影响并重建</Button> : undefined}
        />
      )}
      {probeBanner && <Alert type={probeBanner.ok ? 'success' : 'error'} showIcon closable onClose={() => setProbeBanner(undefined)} message={probeBanner.text} />}

      {health && (
        <Card size="small" title="模型生效态与索引覆盖健康度">
          <Descriptions size="small" bordered column={{ xs: 1, sm: 2, lg: 3 }}>
            <Descriptions.Item label="生效 Embedding">{health.effective_embedding.name || '未配置'} <Tag>{SOURCE_LABEL[health.effective_embedding.source]}</Tag></Descriptions.Item>
            <Descriptions.Item label="生效 Rerank">{health.effective_rerank.name || '未配置'} <Tag>{SOURCE_LABEL[health.effective_rerank.source]}</Tag></Descriptions.Item>
            <Descriptions.Item label="冻结代际 / 指纹">v{health.active_index_generation} · {health.active_embedding_fingerprint || '暂无向量指纹'}</Descriptions.Item>
            <Descriptions.Item label="文档覆盖（解析/词/向量）">{health.parsed_documents}/{health.keyword_indexed_documents}/{health.vector_indexed_documents}（共 {health.total_documents} 篇，仅词 {health.keyword_only_documents}）</Descriptions.Item>
            <Descriptions.Item label="活跃切片向量覆盖率" span={{ xs: 1, sm: 2, lg: 2 }}>
              <Progress percent={Math.round(health.vector_coverage_ratio * 100)} size="small" style={{ maxWidth: 240 }} />
              <Typography.Text type="secondary" style={{ marginLeft: 8 }}>{health.vector_active_chunks}/{health.total_active_chunks}</Typography.Text>
            </Descriptions.Item>
          </Descriptions>
        </Card>
      )}

      <Form form={form} layout="vertical" disabled={!canEdit} onFinish={(v) => saveMut.mutate(v)}>
        <Row gutter={16}>
          <Col xs={24} md={12}>
            <KnowledgeModelBindingCard
              form={form} canEdit={canEdit} health={health}
              embModels={embModels} rrModels={rrModels} chatModels={chatModels}
              testingModel={testModelMut.isPending} onTestModel={(id) => testModelMut.mutate(id)}
            />
          </Col>
          <Col xs={24} md={12}>
            <Card size="small" title="分块与检索策略" extra={<Button size="small" icon={<EyeOutlined />} disabled={false} onClick={() => setPreviewOpen(true)}>分块预览</Button>}>
              <Row gutter={8}>
                <Col span={12}><Form.Item name="chunk_strategy" label="分块策略"><Select options={[{ value: 'docling_hybrid', label: 'Docling HybridChunker 优先' }, { value: 'structure_aware', label: '结构感知回退' }, { value: 'semantic_optional', label: '语义切分（可选）' }]} /></Form.Item></Col>
                <Col span={12}><Form.Item name="chunk_unit" label="分块单位"><Select options={[{ value: 'chars', label: '字符 (chars)' }, { value: 'tokens', label: '词元 (tokens)' }]} /></Form.Item></Col>
                <Col span={8}><Form.Item name="chunk_max_size" label="单块上限"><InputNumber min={64} max={4000} style={{ width: '100%' }} /></Form.Item></Col>
                <Col span={8}><Form.Item name="chunk_overlap" label="重叠窗口"><InputNumber min={0} max={1000} style={{ width: '100%' }} /></Form.Item></Col>
                <Col span={8}><Form.Item name="max_embedding_tokens" label="最大 Token"><InputNumber min={64} max={8192} style={{ width: '100%' }} /></Form.Item></Col>
                <Col span={12}><Form.Item name="retrieval_mode" label="默认检索模式"><Select options={[{ value: 'hybrid', label: '混合检索 (RRF)' }, { value: 'keyword_only', label: '仅关键词' }, { value: 'vector_only', label: '仅向量' }]} /></Form.Item></Col>
                <Col span={6}><Form.Item name="top_k" label="Top-K"><InputNumber min={1} max={50} style={{ width: '100%' }} /></Form.Item></Col>
                <Col span={6}><Form.Item name="rerank_enabled" label="启用重排" valuePropName="checked"><Switch /></Form.Item></Col>
              </Row>
              <Collapse size="small" items={[{
                key: 'adv', label: '高级检索参数（权重 / RRF / 阈值）',
                children: (
                  <Row gutter={8}>
                    <Col span={8}><Form.Item name="vector_weight" label="向量权重"><InputNumber min={0} max={1} step={0.1} style={{ width: '100%' }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="keyword_weight" label="关键词权重"><InputNumber min={0} max={1} step={0.1} style={{ width: '100%' }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="rrf_k" label="RRF k"><InputNumber min={1} max={500} style={{ width: '100%' }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="candidate_k" label="召回候选数"><InputNumber min={5} max={100} style={{ width: '100%' }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="score_threshold" label="相关度阈值"><InputNumber min={0} max={1} step={0.05} style={{ width: '100%' }} /></Form.Item></Col>
                    <Col span={8}><Form.Item name="max_chunks_per_document" label="单文档上限"><InputNumber min={1} max={20} style={{ width: '100%' }} /></Form.Item></Col>
                  </Row>
                ),
              }]} />
            </Card>
          </Col>
        </Row>
        {canEdit && (
          <Space style={{ marginTop: 12 }}>
            <Button type="primary" htmlType="submit" icon={<SaveOutlined />} loading={saveMut.isPending}>保存配置</Button>
            <Button icon={<ReloadOutlined />} loading={previewRebuildMut.isPending} onClick={() => previewRebuildMut.mutate()}>预览并执行安全代际重建</Button>
          </Space>
        )}
      </Form>

      <KnowledgeRebuildPreviewModals
        previewOpen={previewOpen} onClosePreview={() => setPreviewOpen(false)} previewText={previewText}
        onChangePreviewText={setPreviewText} onRunPreview={() => previewChunkMut.mutate()} previewLoading={previewChunkMut.isPending}
        previewResult={previewResult} rebuildPreview={rebuildPreview} onCloseRebuild={() => setRebuildPreview(undefined)}
        onConfirmRebuild={() => startRebuildMut.mutate()} rebuildLoading={startRebuildMut.isPending}
      />
    </Space>
  );
}
