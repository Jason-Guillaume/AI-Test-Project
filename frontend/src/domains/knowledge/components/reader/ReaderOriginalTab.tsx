/**
 * 文档规范化原文分页视图：
 * 严禁拼叠重叠 RAG 切片作为原文，按阅读投影块有界分页展示，支持证据高亮与返回知识总结。
 */
import { ArrowLeftOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Pagination, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { knowledgeCenterApi } from '@/domains/knowledge/api/knowledgeCenterApi';
import { formatPageRange } from '@/domains/knowledge/components/knowledgeLabels';
import { SafeMarkdownView } from '@/domains/knowledge/components/reader/SafeMarkdownView';
import { queryKeys } from '@/shared/api/queryKeys';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';

interface Props {
  projectId: number;
  documentId: number;
  version?: number;
  sectionId?: number;
  highlightedBlockId?: string;
  onReturnToSummary?: () => void;
}

export function ReaderOriginalTab({
  projectId,
  documentId,
  version,
  sectionId,
  highlightedBlockId,
  onReturnToSummary,
}: Props) {
  const [page, setPage] = useState(1);

  const contentQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.content(projectId, documentId, { version, sectionId, page }),
    queryFn: () =>
      knowledgeCenterApi.getDocumentContent(projectId, documentId, {
        version,
        section_id: sectionId,
        page,
        page_size: 20,
      }),
  });

  if (contentQuery.isPending) return <LoadingState tip="正在加载规范化原文..." />;
  if (contentQuery.isError) {
    return <ErrorState error={contentQuery.error} onRetry={contentQuery.refetch} />;
  }

  const data = contentQuery.data;

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      {highlightedBlockId && onReturnToSummary && (
        <Alert
          type="info"
          showIcon
          message={`已定位到证据原文块：${highlightedBlockId}`}
          action={
            <Button size="small" icon={<ArrowLeftOutlined />} onClick={onReturnToSummary}>
              返回知识总结
            </Button>
          }
        />
      )}

      {data.truncated_by_bytes && (
        <Alert
          type="warning"
          showIcon
          message="当前页已触及单页 64KB 有界原文上限，请使用下方分页继续阅读后续内容。"
        />
      )}

      {data.items.length === 0 ? (
        <EmptyState description="当前范围暂无可展示的规范化原文块" />
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          {data.items.map((block) => {
            const isHighlighted = Boolean(highlightedBlockId && block.block_id === highlightedBlockId);
            return (
              <div
                key={`${block.section_id}-${block.block_id}`}
                data-block-id={block.block_id}
                style={{
                  padding: '10px 12px',
                  borderRadius: 'var(--atp-radius-md)',
                  border: `1px solid ${isHighlighted ? 'var(--atp-brand)' : 'var(--atp-border)'}`,
                  background: isHighlighted ? 'var(--atp-brandSoft)' : 'var(--atp-surface)',
                }}
              >
                <Space size={6} wrap style={{ marginBottom: 6 }}>
                  <Tag style={{ marginInlineEnd: 0 }}>{block.block_id}</Tag>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {formatPageRange(block.page_number)}
                  </Typography.Text>
                  {block.heading_path && (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {block.heading_path}
                    </Typography.Text>
                  )}
                </Space>
                <SafeMarkdownView content={block.text} compact />
              </div>
            );
          })}
        </Space>
      )}

      {data.total > data.page_size && (
        <Pagination
          size="small"
          current={page}
          pageSize={data.page_size}
          total={data.total}
          onChange={setPage}
          showTotal={(t) => `共 ${t} 个原文块`}
        />
      )}
    </Space>
  );
}
