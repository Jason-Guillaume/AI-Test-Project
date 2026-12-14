/**
 * 混合检索诊断与双策略并排对比面板（Reference B / K09 / K11）：
 * 支持真实分阶段耗时、降级态、引用复制、原文检查，以及默认关闭的实验性摘要路由提示与溯源轨迹隔离展示。
 */
import { BookOutlined, CopyOutlined, SearchOutlined, SwapOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Card, Col, Descriptions, Drawer, Input, InputNumber, List, Row, Segmented, Space, Switch, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  knowledgeApi,
  type AgentKnowledgeSearchResponse,
  type KnowledgeSearchHit,
  type KnowledgeSearchRequest,
} from '@/domains/knowledge/api/knowledgeApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { EmptyState } from '@/shared/components/StateViews';
import { usePageContext } from '@/shared/context/PageContext';

interface Props {
  projectId: number;
  baseId?: number;
  onOpenInReader?: (docId: number, version?: number, sectionId?: number | null) => void;
}

type ModeOption = 'hybrid' | 'keyword_only' | 'vector_only';

interface SummaryRoutingHint {
  summary_id: number;
  scope_type: string;
  scope_key?: string;
  review_status: string;
  verification_status: string;
  score: number;
  label?: string;
}

interface SummaryRoutingTrace {
  enabled: boolean;
  eligible_summary_count: number;
  matched_hints: SummaryRoutingHint[];
  boosted_hit_count: number;
  fallback_used: boolean;
  routing_ms: number;
  authority_notice?: string;
}

type ExtendedSearchResponse = AgentKnowledgeSearchResponse & {
  summary_routing_trace?: SummaryRoutingTrace | null;
};

type ExtendedSearchRequest = KnowledgeSearchRequest & {
  use_summary_routing?: boolean;
};

function DiagnosticsSummary({ res, label }: { res: ExtendedSearchResponse; label?: string }) {
  const diag = res.diagnostics;
  const timings = diag?.stage_timings_ms;
  const trace = res.summary_routing_trace;
  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      {res.degraded_reason && (
        <Alert type="warning" showIcon message={`检索降级提示：${res.degraded_reason}`} description={diag?.rerank_error || undefined} />
      )}
      <Descriptions size="small" bordered column={label ? { xs: 1, sm: 1, lg: 2 } : { xs: 1, sm: 2, lg: 3 }}>
        {label && <Descriptions.Item label="策略">{label}</Descriptions.Item>}
        <Descriptions.Item label="实际模式"><Tag color="blue">{res.retrieval_mode}</Tag></Descriptions.Item>
        <Descriptions.Item label="Embedding / 状态">{res.embedding_model} ({diag?.effective_embedding_source ?? '-'} / {diag?.vector_status ?? '-'})</Descriptions.Item>
        <Descriptions.Item label="Rerank / 状态">{res.rerank_model || '未启用'} ({diag?.rerank_status ?? 'disabled'})</Descriptions.Item>
        <Descriptions.Item label="向量覆盖率">{Math.round((diag?.vector_coverage_ratio ?? 0) * 100)}%</Descriptions.Item>
        <Descriptions.Item label="召回候选数">向量 {diag?.vector_candidates ?? 0} / 关键词 {diag?.keyword_candidates ?? 0} / 融合 {diag?.fused_candidates ?? 0}</Descriptions.Item>
        <Descriptions.Item label="分阶段耗时 (ms)">
          Emb {timings?.query_embedding_ms ?? 0} · Vec {timings?.vector_recall_ms ?? 0} · Kw {timings?.keyword_recall_ms ?? 0} · RRF {timings?.fusion_ms ?? 0} · RR {timings?.rerank_ms ?? 0} · 总计 {res.latency_ms}ms
        </Descriptions.Item>
      </Descriptions>
      {trace?.enabled && (
        <Card size="small" style={{ background: 'var(--atp-subtle)', borderColor: 'var(--atp-border)' }} title={<Space size={6}><span>摘要路由提示轨迹</span><Tag color="purple">仅候选提示 · 非权威原文</Tag></Space>}>
          <Space direction="vertical" size={4} style={{ width: '100%' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {trace.authority_notice || '摘要路由仅用于候选提示与温和加权，下方原始切片与引用为唯一事实依据。'}
            </Typography.Text>
            <Typography.Text style={{ fontSize: 12 }}>
              可用可信摘要 {trace.eligible_summary_count} 条 · 命中提示 {trace.matched_hints.length} 条 · 加权命中 {trace.boosted_hit_count} 条 · 耗时 {trace.routing_ms}ms
              {trace.fallback_used ? ' · 已完整回退原始混合检索' : ''}
            </Typography.Text>
            {trace.matched_hints.length > 0 && (
              <Space wrap size={4}>
                {trace.matched_hints.map((h) => (
                  <Tag key={h.summary_id} color="geekblue">
                    {h.label || h.scope_key || `摘要#${h.summary_id}`} ({h.verification_status} · {h.score.toFixed(2)})
                  </Tag>
                ))}
              </Space>
            )}
          </Space>
        </Card>
      )}
    </Space>
  );
}

export function KnowledgeRetrievalPanel({ projectId, baseId, onOpenInReader }: Props) {
  const { message } = App.useApp();
  const { addExtraRef, setPanelOpen } = usePageContext();
  const [query, setQuery] = useState('');
  const [mode, setMode] = useState<ModeOption>('hybrid');
  const [topK, setTopK] = useState(5);
  const [rerank, setRerank] = useState(false);
  const [useSummaryRouting, setUseSummaryRouting] = useState(false);
  const [compareEnabled, setCompareEnabled] = useState(false);
  const [compareMode, setCompareMode] = useState<ModeOption>('keyword_only');
  const [compareRerank, setCompareRerank] = useState(false);
  const [primaryRes, setPrimaryRes] = useState<ExtendedSearchResponse>();
  const [compareRes, setCompareRes] = useState<ExtendedSearchResponse>();
  const [inspectHit, setInspectHit] = useState<KnowledgeSearchHit>();

  const searchMut = useMutation({
    mutationFn: async () => {
      const reqA: ExtendedSearchRequest = { query: query.trim(), knowledge_base_id: baseId ?? null, retrieval_mode: mode, top_k: topK, rerank, use_summary_routing: useSummaryRouting, summary_trust_policy: 'approved_only' };
      if (!compareEnabled) {
        const resA = await knowledgeApi.searchHybrid(projectId, reqA);
        return { resA: resA as ExtendedSearchResponse, resB: undefined };
      }
      const reqB: ExtendedSearchRequest = { query: query.trim(), knowledge_base_id: baseId ?? null, retrieval_mode: compareMode, top_k: topK, rerank: compareRerank, use_summary_routing: useSummaryRouting, summary_trust_policy: 'approved_only' };
      const [resA, resB] = await Promise.all([knowledgeApi.searchHybrid(projectId, reqA), knowledgeApi.searchHybrid(projectId, reqB)]);
      return { resA: resA as ExtendedSearchResponse, resB: resB as ExtendedSearchResponse };
    },
    onSuccess: ({ resA, resB }) => { setPrimaryRes(resA); setCompareRes(resB); },
    onError: (e) => message.error(getErrorMessage(e, '检索执行失败')),
  });

  const copyCitation = async (hit: KnowledgeSearchHit) => {
    const label = hit.citation?.citation_label || `[${hit.title}#chunk-${hit.chunk_id}]`;
    try { await navigator.clipboard.writeText(label); message.success(`已复制引用：${label}`); } catch { message.info(label); }
  };

  const renderHitList = (res: ExtendedSearchResponse, counterpart?: ExtendedSearchResponse) => {
    const otherIds = new Set((counterpart?.hits ?? []).map((h) => h.chunk_id));
    if (res.hits.length === 0) return <EmptyState description="本次检索无命中切片，请检查关键词、向量覆盖率或阈值配置" />;
    return (
      <List
        bordered
        size="small"
        dataSource={res.hits}
        renderItem={(hit, idx) => (
          <List.Item>
            <Space direction="vertical" style={{ width: '100%' }} size={6}>
              <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                <Space wrap>
                  <Tag color="blue">#{idx + 1}</Tag>
                  <Typography.Text strong>{hit.title}</Typography.Text>
                  <Tag>v{hit.document_version}</Tag>
                  {hit.page_number ? <Tag>p.{hit.page_number}</Tag> : null}
                  {hit.section_path ? <Typography.Text type="secondary">{hit.section_path}</Typography.Text> : null}
                  {counterpart && !otherIds.has(hit.chunk_id) && <Tag color="gold">仅本策略召回</Tag>}
                </Space>
                <Space size={4} wrap>
                  <Tag color="geekblue">RRF {(hit.rrf_score ?? hit.recall_score).toFixed(3)}</Tag>
                  <Tag color="purple">向量 {hit.vector_score.toFixed(3)}</Tag>
                  <Tag color="cyan">关键词 {hit.keyword_score.toFixed(3)}</Tag>
                  {typeof hit.rerank_score === 'number' && <Tag color="magenta">重排 {hit.rerank_score.toFixed(3)}</Tag>}
                </Space>
              </Space>
              {hit.score_explanation && <Typography.Text type="secondary" style={{ fontSize: 12 }}>{hit.score_explanation}</Typography.Text>}
              <MarkdownViewer content={hit.content} />
              <Space wrap>
                {onOpenInReader && (
                  <Button size="small" type="primary" ghost icon={<BookOutlined />} onClick={() => onOpenInReader(hit.document_id, hit.document_version, hit.section_id)}>在阅读器中打开</Button>
                )}
                <Button size="small" icon={<CopyOutlined />} onClick={() => void copyCitation(hit)}>复制引用</Button>
                <Button size="small" onClick={() => setInspectHit(hit)}>查看原始切片</Button>
                <Button size="small" onClick={() => {
                  addExtraRef({ key: `kb-${hit.document_id}-${hit.chunk_id}`, resource_type: 'knowledge_document', resource_id: hit.document_id, label: hit.title });
                  setPanelOpen(true);
                  message.success('已引用该知识切片至 SuperAgent 上下文');
                }}>引用到 AI 任务</Button>
              </Space>
            </Space>
          </List.Item>
        )}
      />
    );
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap style={{ width: '100%' }}>
        <Input
          aria-label="检索查询词"
          placeholder="输入业务问题、错误码或接口路径进行混合检索诊断..."
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onPressEnter={() => { if (query.trim()) searchMut.mutate(); }}
          style={{ width: 360, maxWidth: '100%' }}
        />
        <Segmented value={mode} onChange={(v) => setMode(v as ModeOption)} options={[{ value: 'hybrid', label: '混合 (RRF)' }, { value: 'keyword_only', label: '仅关键词' }, { value: 'vector_only', label: '仅向量' }]} />
        <Space size={4}><span>Top-K</span><InputNumber aria-label="Top-K" min={1} max={20} value={topK} onChange={(v) => setTopK(v ?? 5)} style={{ width: 64 }} /></Space>
        <Space size={4}><span>Rerank</span><Switch aria-label="启用重排" checked={rerank} onChange={setRerank} /></Space>
        <Space size={4}><span>启用摘要路由提示（实验性，默认关闭）</span><Switch aria-label="启用摘要路由提示" checked={useSummaryRouting} onChange={setUseSummaryRouting} /></Space>
        <Space size={4}><SwapOutlined /><span>双策略对比</span><Switch aria-label="开启双策略对比" checked={compareEnabled} onChange={setCompareEnabled} /></Space>
        <Button type="primary" icon={<SearchOutlined />} disabled={!query.trim()} loading={searchMut.isPending} onClick={() => searchMut.mutate()}>执行检索</Button>
      </Space>

      {compareEnabled && (
        <Space wrap>
          <Typography.Text type="secondary">对照策略 B：</Typography.Text>
          <Segmented size="small" value={compareMode} onChange={(v) => setCompareMode(v as ModeOption)} options={[{ value: 'hybrid', label: '混合 (RRF)' }, { value: 'keyword_only', label: '仅关键词' }, { value: 'vector_only', label: '仅向量' }]} />
          <Space size={4}><span>策略 B 重排</span><Switch size="small" checked={compareRerank} onChange={setCompareRerank} /></Space>
        </Space>
      )}

      {!primaryRes ? (
        <EmptyState description="输入查询词后点击「执行检索」，可查看各阶段真实延迟、降级原因、评分拆解或对比两种检索策略" />
      ) : compareEnabled && compareRes ? (
        <Row gutter={[12, 12]}>
          <Col xs={24} lg={12}>
            <Card size="small" title={`策略 A（${primaryRes.retrieval_mode} · ${primaryRes.latency_ms}ms）`}>
              <Space direction="vertical" style={{ width: '100%' }} size={8}><DiagnosticsSummary res={primaryRes} label="策略 A" />{renderHitList(primaryRes, compareRes)}</Space>
            </Card>
          </Col>
          <Col xs={24} lg={12}>
            <Card size="small" title={`策略 B（${compareRes.retrieval_mode} · ${compareRes.latency_ms}ms）`}>
              <Space direction="vertical" style={{ width: '100%' }} size={8}><DiagnosticsSummary res={compareRes} label="策略 B" />{renderHitList(compareRes, primaryRes)}</Space>
            </Card>
          </Col>
        </Row>
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={10}><DiagnosticsSummary res={primaryRes} />{renderHitList(primaryRes)}</Space>
      )}

      <Drawer title={inspectHit?.citation?.citation_label ?? '原始切片溯源'} width="min(720px, 100vw)" open={Boolean(inspectHit)} onClose={() => setInspectHit(undefined)}>
        {inspectHit && (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="文档 / 版本">{inspectHit.title} (v{inspectHit.document_version})</Descriptions.Item>
              <Descriptions.Item label="切片 ID / 类型">#{inspectHit.chunk_id} ({inspectHit.chunk_type})</Descriptions.Item>
              <Descriptions.Item label="章节路径">{inspectHit.section_path || '-'}</Descriptions.Item>
              <Descriptions.Item label="页码 / 权限范围">{inspectHit.page_number ?? '-'} · {inspectHit.permission_scope}</Descriptions.Item>
              <Descriptions.Item label="评分说明" span={2}>{inspectHit.score_explanation}</Descriptions.Item>
            </Descriptions>
            <MarkdownViewer content={inspectHit.content} />
          </Space>
        )}
      </Drawer>
    </Space>
  );
}
