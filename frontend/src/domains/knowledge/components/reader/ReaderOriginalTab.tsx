/**
 * 文档规范化原文游标分页视图（KC-07 / KC-14）：
 * 基于后端 next_cursor 增量拉取并无损拼接跨页截断块，严禁跳块或伪造证据定位状态。
 */
import { ArrowLeftOutlined } from '@ant-design/icons';
import { useInfiniteQuery } from '@tanstack/react-query';
import { Alert, Button, Space, Tag, Typography } from 'antd';
import { useMemo } from 'react';
import {
  knowledgeCenterApi,
  type DocumentContentBlockOut,
  type DocumentContentPageOut,
} from '@/domains/knowledge/api/knowledgeCenterApi';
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

type ExtendedContentPage = DocumentContentPageOut & { next_cursor?: string | null };

function mergeContinuousBlocks(pages: ExtendedContentPage[]): DocumentContentBlockOut[] {
  const merged: DocumentContentBlockOut[] = [];
  for (const p of pages) {
    for (const blk of p.items) {
      const prev = merged[merged.length - 1];
      if (prev && prev.section_id === blk.section_id && prev.block_id === blk.block_id) {
        merged[merged.length - 1] = { ...prev, text: `${prev.text}${blk.text}` };
      } else {
        merged.push(blk);
      }
    }
  }
  return merged;
}

export function ReaderOriginalTab({
  projectId,
  documentId,
  version,
  sectionId,
  highlightedBlockId,
  onReturnToSummary,
}: Props) {
  const contentQuery = useInfiniteQuery<ExtendedContentPage>({
    queryKey: queryKeys.knowledgeCenter.content(projectId, documentId, { version, sectionId, mode: 'cursor' }),
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      knowledgeCenterApi.getDocumentContent(projectId, documentId, {
        version,
        section_id: sectionId,
        page_size: 20,
        cursor: pageParam as string | undefined,
      }) as Promise<ExtendedContentPage>,
    getNextPageParam: (lastPage) => (lastPage.has_more && lastPage.next_cursor ? lastPage.next_cursor : undefined),
  });

  const blocks = useMemo(
    () => mergeContinuousBlocks(contentQuery.data?.pages ?? []),
    [contentQuery.data?.pages],
  );

  if (contentQuery.isPending) return <LoadingState tip="正在加载规范化原文..." />;
  if (contentQuery.isError) return <ErrorState error={contentQuery.error} onRetry={contentQuery.refetch} />;

  const lastPage = contentQuery.data.pages[contentQuery.data.pages.length - 1];
  const hasMore = Boolean(contentQuery.hasNextPage);
  const hitBlock = Boolean(highlightedBlockId && blocks.some((b) => b.block_id === highlightedBlockId));

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      {highlightedBlockId && (
        <Alert
          type={hitBlock ? 'info' : 'warning'}
          showIcon
          message={
            hitBlock
              ? `已定位到证据原文块：${highlightedBlockId}`
              : hasMore
                ? `当前已加载分页中尚未包含证据块 ${highlightedBlockId}，请点击下方「加载后续原文」继续定位`
                : `未能精确定位到证据原文块（${highlightedBlockId}），原文结构或版本可能已变化`
          }
          action={
            onReturnToSummary ? (
              <Button size="small" icon={<ArrowLeftOutlined />} onClick={onReturnToSummary}>
                返回知识总结
              </Button>
            ) : undefined
          }
        />
      )}

      {lastPage?.truncated_by_bytes && hasMore && (
        <Alert
          type="warning"
          showIcon
          message="当前页已触及单页 64KB 有界原文上限，请点击下方按钮按游标续读后续内容（无损拼接）。"
        />
      )}

      {blocks.length === 0 ? (
        <EmptyState description="当前范围暂无可展示的规范化原文块" />
      ) : (
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          {blocks.map((block) => {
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

      {hasMore && (
        <Space style={{ justifyContent: 'center', width: '100%', paddingTop: 4 }}>
          <Button
            size="small"
            loading={contentQuery.isFetchingNextPage}
            onClick={() => void contentQuery.fetchNextPage()}
          >
            加载后续原文（已展示 {blocks.length} / {lastPage?.total ?? blocks.length} 块）
          </Button>
        </Space>
      )}
    </Space>
  );
}
