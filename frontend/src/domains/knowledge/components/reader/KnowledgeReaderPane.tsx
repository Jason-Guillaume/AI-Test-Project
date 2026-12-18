/**
 * 知识浏览中间阅读主栏（KC02 / KC03 / KC04 / KC08）：
 * 承载「知识总结」「文档原文」「原始切片」「版本对比」四视角，清晰区分文档与章节作用域。
 */
import { RollbackOutlined } from '@ant-design/icons';
import { Button, Space, Tabs, Tag, Typography } from 'antd';
import type {
  DocumentDetailOut,
  EvidenceAnchor,
  SectionDetailOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { CATEGORY_LABELS, formatPageRange } from '@/domains/knowledge/components/knowledgeLabels';
import { ReaderChunksTab, ReaderCompareTab } from '@/domains/knowledge/components/reader/ReaderCompareTab';
import { ReaderOriginalTab } from '@/domains/knowledge/components/reader/ReaderOriginalTab';
import { ReaderSummaryView } from '@/domains/knowledge/components/reader/ReaderSummaryView';
import { EmptyState, LoadingState } from '@/shared/components/StateViews';

export type ReaderInnerTab = 'summary' | 'original' | 'chunks' | 'compare';

interface Props {
  projectId: number;
  documentDetail?: DocumentDetailOut;
  viewingVersion?: number;
  sectionDetail?: SectionDetailOut;
  loading: boolean;
  activeTab: ReaderInnerTab;
  onTabChange: (tab: ReaderInnerTab) => void;
  highlightedBlockId?: string;
  onClearSection: () => void;
  onSelectEvidence: (ev: EvidenceAnchor) => void;
  onReturnToSummary: () => void;
}

export function KnowledgeReaderPane({
  projectId,
  documentDetail,
  viewingVersion,
  sectionDetail,
  loading,
  activeTab,
  onTabChange,
  highlightedBlockId,
  onClearSection,
  onSelectEvidence,
  onReturnToSummary,
}: Props) {
  if (loading) return <LoadingState tip="正在加载知识内容..." />;
  if (!documentDetail) {
    return <EmptyState description="请在左侧目录选择一篇文档或章节开始阅读" />;
  }

  const detailExtra = documentDetail as DocumentDetailOut & {
    viewing_version?: number;
    is_historical_version?: boolean;
  };
  const activeVersion = viewingVersion ?? detailExtra.viewing_version ?? documentDetail.current_version;
  const isHistorical = Boolean(detailExtra.is_historical_version || activeVersion !== documentDetail.current_version);
  const isSectionScope = Boolean(sectionDetail);
  const currentSummary = isSectionScope ? sectionDetail!.current_summary : documentDetail.current_summary;
  const fallbackText = isSectionScope ? sectionDetail!.normalized_text : undefined;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 10, minWidth: 0 }}>
      <div
        style={{
          padding: '10px 12px',
          borderRadius: 'var(--atp-radius-md)',
          background: 'var(--atp-subtle)',
          border: '1px solid var(--atp-border)',
        }}
      >
        <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
          <Space direction="vertical" size={2}>
            <Space size={6} wrap>
              <Tag color={isSectionScope ? 'cyan' : 'geekblue'}>
                {isSectionScope ? '章节级视图' : '文档级视图'}
              </Tag>
              <Typography.Text strong style={{ fontSize: 15, color: 'var(--atp-text)' }}>
                {isSectionScope ? sectionDetail!.section.title : documentDetail.title}
              </Typography.Text>
            </Space>
            <Space size={8} wrap>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                文档：{documentDetail.title}（v{activeVersion}）
              </Typography.Text>
              {isHistorical && (
                <Tag color="orange" style={{ marginInlineEnd: 0 }}>
                  历史版本只读（当前最新 v{documentDetail.current_version}）
                </Tag>
              )}
              <Tag style={{ marginInlineEnd: 0 }}>
                {CATEGORY_LABELS[documentDetail.category] ?? documentDetail.category}
              </Tag>
              {isSectionScope && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {formatPageRange(sectionDetail!.section.page_start, sectionDetail!.section.page_end)}
                </Typography.Text>
              )}
            </Space>
          </Space>
          {isSectionScope && (
            <Button size="small" icon={<RollbackOutlined />} onClick={onClearSection}>
              返回文档总览
            </Button>
          )}
        </Space>
      </div>

      <Tabs
        size="small"
        activeKey={activeTab}
        onChange={(k) => onTabChange(k as ReaderInnerTab)}
        items={[
          {
            key: 'summary',
            label: isSectionScope ? '章节总结' : '知识总结',
            children: (
              <ReaderSummaryView
                summary={currentSummary}
                fallbackText={fallbackText}
                onSelectEvidence={onSelectEvidence}
              />
            ),
          },
          {
            key: 'original',
            label: '文档原文',
            children: (
              <ReaderOriginalTab
                projectId={projectId}
                documentId={documentDetail.id}
                version={activeVersion}
                sectionId={sectionDetail?.section.id}
                highlightedBlockId={highlightedBlockId}
                onReturnToSummary={onReturnToSummary}
              />
            ),
          },
          {
            key: 'chunks',
            label: `原始切片 (${documentDetail.chunk_count})`,
            children: <ReaderChunksTab projectId={projectId} documentId={documentDetail.id} />,
          },
          {
            key: 'compare',
            label: `版本对比 (${documentDetail.version_count})`,
            children: <ReaderCompareTab projectId={projectId} documentId={documentDetail.id} />,
          },
        ]}
      />
    </div>
  );
}
