/**
 * 知识总结内容视图：
 * 对齐 SummaryStatusBriefOut 与 SummaryPayload（abstract / source_facts / source_rules /
 * source_constraints / test_suggestions / unknowns / limitations / evidence_anchors）；
 * 严禁将原文摘录回退标注为 AI 总结。
 */
import { FileSearchOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Space, Tag, Typography } from 'antd';
import {
  parseSummaryPayload,
  type EvidenceAnchor,
  type SummaryStatusBriefOut,
} from '@/domains/knowledge/api/knowledgeCenterTypes';
import {
  formatPageRange,
  REVIEW_STATUS_META,
  SUMMARY_STATUS_META,
} from '@/domains/knowledge/components/knowledgeLabels';
import { SafeMarkdownView } from '@/domains/knowledge/components/reader/SafeMarkdownView';
import { EmptyState } from '@/shared/components/StateViews';

interface Props {
  summary?: SummaryStatusBriefOut | null;
  fallbackText?: string | null;
  onSelectEvidence: (ev: EvidenceAnchor) => void;
}

export function ReaderSummaryView({ summary, fallbackText, onSelectEvidence }: Props) {
  const payload = parseSummaryPayload(summary?.summary_json);
  const isExtractive = Boolean(payload.is_extractive_fallback);
  const genStatus = summary?.generation_status ?? 'not_generated';
  const hasRealAiSummary =
    Boolean(summary) &&
    !isExtractive &&
    ['ready', 'partial', 'stale'].includes(genStatus) &&
    Boolean(summary!.summary_text || payload.abstract);

  if (!hasRealAiSummary) {
    const previewContent = isExtractive ? (summary?.summary_text || payload.abstract) : fallbackText;
    return (
      <Space direction="vertical" style={{ width: '100%' }} size={10}>
        <Alert
          type="info"
          showIcon
          message={
            genStatus === 'failed'
              ? 'AI 摘要生成失败，请查看右侧任务状态后重试'
              : genStatus === 'running' || genStatus === 'queued'
                ? 'AI 摘要任务正在后台执行中，完成后将自动刷新'
                : '当前范围尚未生成 AI 知识总结'
          }
          description="下方仅展示规范化原文摘录回退（非 AI 生成总结），可在右侧操作栏触发 AI 摘要生成。"
        />
        {previewContent ? (
          <Card
            size="small"
            title={
              <Space>
                <span>原文摘录预览</span>
                <Tag color="default">原文摘录回退（非 AI 总结）</Tag>
              </Space>
            }
          >
            <SafeMarkdownView content={previewContent.slice(0, 1600)} />
          </Card>
        ) : (
          <EmptyState description="暂无可展示的摘录预览，请切换至「文档原文」查看完整内容" />
        )}
      </Space>
    );
  }

  const s = summary!;
  const sumMeta = SUMMARY_STATUS_META[genStatus as keyof typeof SUMMARY_STATUS_META] ?? { label: genStatus, color: 'default' };
  const revMeta = REVIEW_STATUS_META[s.review_status as keyof typeof REVIEW_STATUS_META] ?? { label: s.review_status, color: 'default' };
  const anchors = payload.evidence_anchors ?? [];
  const facts = payload.source_facts ?? [];
  const rules = payload.source_rules ?? [];
  const constraints = payload.source_constraints ?? [];
  const suggestions = payload.test_suggestions ?? [];
  const unknowns = payload.unknowns ?? [];

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap size={6}>
        <Tag color={sumMeta.color}>{sumMeta.label}</Tag>
        <Tag color={revMeta.color}>{revMeta.label}</Tag>
        {s.revision_number ? <Tag>修订 r{s.revision_number}</Tag> : null}
        {genStatus === 'partial' && s.coverage_total > 0 && (
          <Tag color="orange">部分覆盖：{s.coverage_processed}/{s.coverage_total}</Tag>
        )}
      </Space>

      {genStatus === 'stale' && (
        <Alert
          type="warning"
          showIcon
          message="当前总结已过期"
          description={s.stale_reason || '文档已产生新版本或重解析，建议在右侧触发重新生成。'}
        />
      )}

      {payload.abstract && (
        <Card size="small" style={{ background: 'var(--atp-subtle)', borderColor: 'var(--atp-border)' }}>
          <Typography.Text strong style={{ display: 'block', marginBottom: 4 }}>核心摘要</Typography.Text>
          <SafeMarkdownView content={payload.abstract} compact />
        </Card>
      )}

      {s.summary_text && (
        <Card size="small" title="结构化知识总结">
          <SafeMarkdownView content={s.summary_text} />
        </Card>
      )}

      {(facts.length > 0 || rules.length > 0 || constraints.length > 0) && (
        <Card size="small" title="原文事实、业务规则与约束">
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            {facts.length > 0 && (
              <div>
                <Typography.Text strong>原文事实</Typography.Text>
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {facts.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              </div>
            )}
            {rules.length > 0 && (
              <div>
                <Typography.Text strong>业务规则</Typography.Text>
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {rules.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              </div>
            )}
            {constraints.length > 0 && (
              <div>
                <Typography.Text strong style={{ color: 'var(--atp-warning)' }}>约束与限制</Typography.Text>
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {constraints.map((item, i) => <li key={i}>{item}</li>)}
                </ul>
              </div>
            )}
          </Space>
        </Card>
      )}

      {suggestions.length > 0 && (
        <Card size="small" title="AI 推断测试建议（非原文事实）">
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            {suggestions.map((sug, idx) => (
              <div key={idx} style={{ padding: '6px 8px', borderRadius: 'var(--atp-radius-sm)', background: 'var(--atp-subtle)' }}>
                <Space size={6} wrap>
                  <Tag color="purple">{sug.kind === 'inference' ? 'AI 推断' : (sug.kind || '建议')}</Tag>
                  <Typography.Text strong>{sug.title}</Typography.Text>
                </Space>
                {sug.rationale && (
                  <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 2 }}>
                    {sug.rationale}
                  </Typography.Text>
                )}
              </div>
            ))}
          </Space>
        </Card>
      )}

      {unknowns.length > 0 && (
        <Alert type="warning" showIcon message="待澄清项" description={unknowns.join('；')} />
      )}

      {anchors.length > 0 && (
        <Card size="small" title={`引用证据锚点（${anchors.length} 条，点击溯源原文）`}>
          <Space wrap size={6}>
            {anchors.map((ev) => (
              <Button key={ev.evidence_id} size="small" icon={<FileSearchOutlined />} onClick={() => onSelectEvidence(ev)}>
                {ev.evidence_id} · {formatPageRange(ev.page_number)}
              </Button>
            ))}
          </Space>
        </Card>
      )}
    </Space>
  );
}
