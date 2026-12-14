/**
 * 知识浏览右侧溯源与操作栏（KC03 / KC04 / KC08 / KC10）：
 * 来源元数据（缺页码显式「页码不可用」）、证据原文解析、摘要任务与审核、真实关联资产与 SuperAgent 交接。
 */
import { ArrowLeftOutlined, LinkOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Card, Descriptions, List, Space, Tag, Typography } from 'antd';
import {
  knowledgeCenterApi,
  type DocumentDetailOut,
  type EvidenceAnchor,
  type SectionDetailOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
import { formatPageRange } from '@/domains/knowledge/components/knowledgeLabels';
import { KnowledgeHandoffActions } from '@/domains/knowledge/components/reader/KnowledgeHandoffActions';
import { SourceSummaryControls } from '@/domains/knowledge/components/reader/SourceSummaryControls';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { EmptyState } from '@/shared/components/StateViews';

interface Props {
  projectId: number;
  baseId?: number;
  documentDetail?: DocumentDetailOut;
  sectionDetail?: SectionDetailOut;
  activeEvidence?: EvidenceAnchor;
  canEdit: boolean;
  onJumpToOriginalBlock: (blockId: string) => void;
  onReturnToSummary: () => void;
}

const EVIDENCE_STATUS_META: Record<string, { label: string; color: string }> = {
  verified: { label: '原文哈希校验通过', color: 'green' },
  excerpt_mismatch: { label: '原文哈希不匹配', color: 'orange' },
  unavailable: { label: '证据原文不可用', color: 'red' },
};

export function KnowledgeSourcePane({
  projectId,
  baseId,
  documentDetail,
  sectionDetail,
  activeEvidence,
  canEdit,
  onJumpToOriginalBlock,
  onReturnToSummary,
}: Props) {
  const currentSummary = sectionDetail ? sectionDetail.current_summary : documentDetail?.current_summary;
  const resolvedSectionId = activeEvidence?.section_id ?? sectionDetail?.section.id;

  const evidenceQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.evidence(projectId, {
      document_id: activeEvidence?.document_id,
      document_version: activeEvidence?.document_version,
      section_id: resolvedSectionId,
      block_id: activeEvidence?.block_id,
    }),
    queryFn: () =>
      knowledgeCenterApi.resolveEvidence(projectId, {
        document_id: activeEvidence!.document_id,
        document_version: activeEvidence!.document_version,
        section_id: resolvedSectionId!,
        block_id: activeEvidence!.block_id,
        start_offset: activeEvidence!.start_offset ?? null,
        end_offset: activeEvidence!.end_offset ?? null,
        excerpt_hash: activeEvidence!.excerpt_hash ?? null,
      }),
    enabled: Boolean(activeEvidence && resolvedSectionId),
  });

  const relatedQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.relatedAssets(projectId, documentDetail?.id ?? 0),
    queryFn: () => knowledgeCenterApi.listRelatedAssets(projectId, documentDetail!.id),
    enabled: Boolean(documentDetail?.id),
  });

  if (!documentDetail) return <EmptyState description="选择文档后在此查看来源溯源、证据与操作" />;

  const pageText = sectionDetail
    ? formatPageRange(sectionDetail.section.page_start, sectionDetail.section.page_end)
    : formatPageRange(activeEvidence?.page_number ?? null);
  const relatedItems = relatedQuery.data?.items ?? [];

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      <Card size="small" title="来源与版本溯源">
        <Descriptions size="small" column={1}>
          <Descriptions.Item label="版本 / 解析器">v{documentDetail.current_version} · {documentDetail.parser_used || '标准解析'}</Descriptions.Item>
          <Descriptions.Item label="页码定位">{pageText}</Descriptions.Item>
          <Descriptions.Item label="投影修订">{documentDetail.active_projection_revision || '暂无'}</Descriptions.Item>
          <Descriptions.Item label="来源引用">{documentDetail.source_ref || documentDetail.source_origin}</Descriptions.Item>
        </Descriptions>
      </Card>

      {activeEvidence && (
        <Card
          size="small"
          title={`证据解析 · ${activeEvidence.evidence_id}`}
          extra={
            <Button size="small" type="link" icon={<ArrowLeftOutlined />} onClick={onReturnToSummary}>
              返回总结
            </Button>
          }
        >
          {evidenceQuery.isError ? (
            <Alert type="error" showIcon message={getErrorMessage(evidenceQuery.error, '证据校验失败')} />
          ) : evidenceQuery.data ? (
            <Space direction="vertical" size={6} style={{ width: '100%' }}>
              <Space wrap size={4}>
                <Tag color={EVIDENCE_STATUS_META[evidenceQuery.data.status]?.color ?? 'default'}>
                  {EVIDENCE_STATUS_META[evidenceQuery.data.status]?.label ?? evidenceQuery.data.status}
                </Tag>
                <Tag>{formatPageRange(evidenceQuery.data.page_number)}</Tag>
              </Space>
              {evidenceQuery.data.reason && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{evidenceQuery.data.reason}</Typography.Text>
              )}
              <Typography.Paragraph
                style={{
                  margin: 0, padding: 8, borderRadius: 'var(--atp-radius-sm)',
                  background: 'var(--atp-subtle)', fontSize: 12.5,
                }}
              >
                {evidenceQuery.data.excerpt || evidenceQuery.data.block_text || '无可展示原文'}
              </Typography.Paragraph>
              {evidenceQuery.data.block_id && (
                <Button size="small" onClick={() => onJumpToOriginalBlock(evidenceQuery.data.block_id)}>
                  在文档原文中定位块 {evidenceQuery.data.block_id}
                </Button>
              )}
            </Space>
          ) : (
            <Typography.Text type="secondary">正在校验原文证据锚点...</Typography.Text>
          )}
        </Card>
      )}

      {canEdit && (
        <SourceSummaryControls
          projectId={projectId}
          baseId={documentDetail.knowledge_base_id ?? baseId}
          documentId={documentDetail.id}
          sectionId={sectionDetail?.section.id}
          currentSummary={currentSummary}
        />
      )}

      <Card size="small" title={`关联业务资产 (${relatedQuery.data?.total ?? 0})`}>
        {relatedItems.length === 0 ? (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {relatedQuery.data?.notice || '暂无已验证的同步关联资产'}
          </Typography.Text>
        ) : (
          <List
            size="small"
            dataSource={relatedItems}
            renderItem={(asset) => (
              <List.Item style={{ padding: '4px 0' }}>
                <Space size={6} wrap>
                  <LinkOutlined style={{ color: 'var(--atp-brand)' }} />
                  <Tag style={{ marginInlineEnd: 0 }}>{asset.asset_type}</Tag>
                  <Typography.Text style={{ fontSize: 12.5 }}>{asset.title}</Typography.Text>
                  {asset.verified && <Tag color="green" style={{ marginInlineEnd: 0 }}>已验证</Tag>}
                </Space>
              </List.Item>
            )}
          />
        )}
      </Card>

      <KnowledgeHandoffActions
        projectId={projectId}
        baseId={documentDetail.knowledge_base_id ?? baseId}
        documentId={documentDetail.id}
        documentVersion={documentDetail.current_version}
        projectionRevision={documentDetail.active_projection_revision}
        documentTitle={documentDetail.title}
        sectionId={sectionDetail?.section.id}
        sectionTitle={sectionDetail?.section.title}
      />
    </Space>
  );
}
