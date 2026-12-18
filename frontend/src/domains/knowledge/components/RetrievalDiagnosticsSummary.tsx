/**
 * 知识混合检索诊断与摘要路由提示轨迹展示卡片。
 */
import { Alert, Card, Descriptions, Space, Tag, Typography } from 'antd';
import type { AgentKnowledgeSearchResponse } from '@/domains/knowledge/api/knowledgeApi';

export interface SummaryRoutingHint {
  summary_id: number;
  scope_type: string;
  scope_key?: string;
  review_status: string;
  verification_status: string;
  score: number;
  label?: string;
}

export interface SummaryRoutingTrace {
  enabled: boolean;
  eligible_summary_count: number;
  matched_hints: SummaryRoutingHint[];
  boosted_hit_count: number;
  fallback_used: boolean;
  routing_ms: number;
  authority_notice?: string;
}

export type ExtendedSearchResponse = AgentKnowledgeSearchResponse & {
  summary_routing_trace?: SummaryRoutingTrace | null;
};

export function RetrievalDiagnosticsSummary({ res, label }: { res: ExtendedSearchResponse; label?: string }) {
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
