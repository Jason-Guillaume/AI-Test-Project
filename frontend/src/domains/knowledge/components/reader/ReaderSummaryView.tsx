/**
 * 知识总结内容视图（K11）：
 * 展示核验状态（verification_status）、冲突来源声明（conflicts）、字符级覆盖度与局限性，
 * 严格区分原文引证事实/规则与 AI 推断测试建议，严禁将原文摘录回退标注为 AI 总结。
 */
import { FileSearchOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Space, Tag, Typography } from 'antd';
import { parseSummaryPayload, type EvidenceAnchor, type SummaryStatusBriefOut } from '@/domains/knowledge/api/knowledgeCenterTypes';
import { formatPageRange, REVIEW_STATUS_META, SUMMARY_STATUS_META } from '@/domains/knowledge/components/knowledgeLabels';
import { SafeMarkdownView } from '@/domains/knowledge/components/reader/SafeMarkdownView';
import { EmptyState } from '@/shared/components/StateViews';

interface Props {
  summary?: SummaryStatusBriefOut | null;
  fallbackText?: string | null;
  onSelectEvidence: (ev: EvidenceAnchor) => void;
}

interface CitedEntry { text: string; evidence_ids?: string[]; }
interface ConflictEntry { statement_a: string; evidence_ids_a?: string[]; statement_b: string; evidence_ids_b?: string[]; note?: string; }
interface ExtendedCoverage { processed?: number; total?: number; source_chars_processed?: number; source_chars_total?: number; limitations?: string[]; }

const VERIFICATION_STATUS_META: Record<string, { label: string; color: string }> = {
  human_approved: { label: '人工已核准', color: 'green' },
  grounding_checked: { label: '确定性核验通过', color: 'cyan' },
  structurally_valid: { label: '仅结构校验', color: 'blue' },
  ambiguous_legacy: { label: '历史歧义待重生', color: 'orange' },
  unverified: { label: '未核验', color: 'default' },
};

function normalizeCitedItems(items: unknown): CitedEntry[] {
  if (!Array.isArray(items)) return [];
  return items
    .map((item) => {
      if (typeof item === 'string') return { text: item };
      if (item && typeof item === 'object' && 'text' in item) {
        const obj = item as { text?: unknown; evidence_ids?: unknown };
        if (typeof obj.text === 'string' && obj.text.trim()) {
          return {
            text: obj.text,
            evidence_ids: Array.isArray(obj.evidence_ids)
              ? obj.evidence_ids.filter((x): x is string => typeof x === 'string')
              : [],
          };
        }
      }
      return null;
    })
    .filter((x): x is CitedEntry => x !== null);
}

function normalizeAnchors(raw: unknown): EvidenceAnchor[] {
  if (Array.isArray(raw)) return raw as EvidenceAnchor[];
  if (raw && typeof raw === 'object') return Object.values(raw as Record<string, EvidenceAnchor>);
  return [];
}

function CitedListBlock({ title, items, color }: { title: string; items: CitedEntry[]; color?: string }) {
  if (items.length === 0) return null;
  return (
    <div>
      <Typography.Text strong style={color ? { color } : undefined}>{title}</Typography.Text>
      <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
        {items.map((item, i) => (
          <li key={i} style={{ marginBottom: 4 }}>
            <span>{item.text}</span>
            {item.evidence_ids && item.evidence_ids.length > 0 && (
              <Space size={4} wrap style={{ marginLeft: 6 }}>
                {item.evidence_ids.map((eid) => (
                  <Tag key={eid} style={{ fontSize: 11, marginInlineEnd: 0 }}>{eid}</Tag>
                ))}
              </Space>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ReaderSummaryView({ summary, fallbackText, onSelectEvidence }: Props) {
  const rawJson = (summary?.summary_json ?? {}) as Record<string, unknown>;
  const payload = parseSummaryPayload(summary?.summary_json);
  const isExtractive = Boolean(payload.is_extractive_fallback);
  const genStatus = summary?.generation_status ?? 'not_generated';
  const hasRealAiSummary =
    Boolean(summary) && !isExtractive && ['ready', 'partial', 'stale'].includes(genStatus) &&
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
          <Card size="small" title={<Space><span>原文摘录预览</span><Tag color="default">原文摘录回退（非 AI 总结）</Tag></Space>}>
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
  const verificationKey = String(
    (s as { verification_status?: string }).verification_status ?? rawJson.verification_status ?? 'unverified',
  );
  const verMeta = VERIFICATION_STATUS_META[verificationKey] ?? VERIFICATION_STATUS_META.unverified;
  const coverage = (payload.coverage ?? {}) as ExtendedCoverage;
  const charsProcessed = coverage.source_chars_processed ?? 0;
  const charsTotal = coverage.source_chars_total ?? 0;
  const limitations = Array.from(new Set([...(payload.limitations ?? []), ...(coverage.limitations ?? [])].filter(Boolean)));
  const conflicts = Array.isArray(rawJson.conflicts) ? (rawJson.conflicts as ConflictEntry[]) : [];
  const anchors = normalizeAnchors(rawJson.evidence_anchors);
  const facts = normalizeCitedItems(rawJson.source_facts);
  const rules = normalizeCitedItems(rawJson.source_rules);
  const constraints = normalizeCitedItems(rawJson.source_constraints);
  const suggestions = payload.test_suggestions ?? [];
  const unknowns = payload.unknowns ?? [];

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap size={6}>
        <Tag color={sumMeta.color}>{sumMeta.label}</Tag>
        <Tag color={verMeta.color}>{verMeta.label}</Tag>
        <Tag color={revMeta.color}>{revMeta.label}</Tag>
        {s.revision_number ? <Tag>修订 r{s.revision_number}</Tag> : null}
        {s.coverage_total > 0 && (
          <Tag color={genStatus === 'partial' ? 'orange' : 'default'}>
            分片覆盖：{s.coverage_processed}/{s.coverage_total}
          </Tag>
        )}
        {charsTotal > 0 && (
          <Tag color={charsProcessed < charsTotal ? 'orange' : 'default'}>
            字符覆盖：{charsProcessed.toLocaleString()}/{charsTotal.toLocaleString()}
          </Tag>
        )}
      </Space>

      {genStatus === 'stale' && (
        <Alert type="warning" showIcon message="当前总结已过期" description={s.stale_reason || '文档已产生新版本或重解析，建议在右侧触发重新生成。'} />
      )}
      {limitations.length > 0 && (
        <Alert type="info" showIcon message="覆盖范围与局限性说明" description={limitations.join('；')} />
      )}

      {payload.abstract && (
        <Card size="small" style={{ background: 'var(--atp-subtle)', borderColor: 'var(--atp-border)' }}>
          <Typography.Text strong style={{ display: 'block', marginBottom: 4 }}>核心摘要</Typography.Text>
          <SafeMarkdownView content={payload.abstract} compact />
        </Card>
      )}

      {s.summary_text && (
        <Card size="small" title="结构化知识总结"><SafeMarkdownView content={s.summary_text} /></Card>
      )}

      {conflicts.length > 0 && (
        <Card size="small" title={`冲突来源声明（${conflicts.length} 处）`} style={{ borderColor: 'var(--atp-warning)' }}>
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            {conflicts.map((c, idx) => (
              <div key={idx} style={{ padding: '6px 8px', borderRadius: 'var(--atp-radius-sm)', background: 'var(--atp-subtle)' }}>
                <div><Tag color="orange">来源 A</Tag><span>{c.statement_a}</span> {(c.evidence_ids_a ?? []).map((id) => <Tag key={id}>{id}</Tag>)}</div>
                <div style={{ marginTop: 4 }}><Tag color="volcano">来源 B</Tag><span>{c.statement_b}</span> {(c.evidence_ids_b ?? []).map((id) => <Tag key={id}>{id}</Tag>)}</div>
                {c.note && <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 4 }}>说明：{c.note}</Typography.Text>}
              </div>
            ))}
          </Space>
        </Card>
      )}

      {(facts.length > 0 || rules.length > 0 || constraints.length > 0) && (
        <Card size="small" title={<Space><span>原文引证事实、业务规则与约束</span><Tag color="cyan">原文引证</Tag></Space>}>
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            <CitedListBlock title="原文事实" items={facts} />
            <CitedListBlock title="业务规则" items={rules} />
            <CitedListBlock title="约束与限制" items={constraints} color="var(--atp-warning)" />
          </Space>
        </Card>
      )}

      {suggestions.length > 0 && (
        <Card size="small" title={<Space><span>AI 推断测试建议（非原文事实）</span><Tag color="purple">AI 推断</Tag></Space>}>
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            {suggestions.map((sug, idx) => (
              <div key={idx} style={{ padding: '6px 8px', borderRadius: 'var(--atp-radius-sm)', background: 'var(--atp-subtle)' }}>
                <Space size={6} wrap>
                  <Tag color="purple">AI 推断</Tag>
                  <Typography.Text strong>{sug.title}</Typography.Text>
                </Space>
                {sug.rationale && <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 2 }}>{sug.rationale}</Typography.Text>}
              </div>
            ))}
          </Space>
        </Card>
      )}

      {unknowns.length > 0 && <Alert type="warning" showIcon message="待澄清项" description={unknowns.join('；')} />}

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
