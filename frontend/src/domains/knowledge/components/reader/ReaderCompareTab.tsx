/**
 * 技术切片分页视图与双版本有界对比视图（KC02 / KC08）。
 */
import { useQuery } from '@tanstack/react-query';
import { Alert, Card, Pagination, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { knowledgeCenterApi } from '@/domains/knowledge/api/knowledgeCenterApi';
import { formatPageRange } from '@/domains/knowledge/components/knowledgeLabels';
import { SafeMarkdownView } from '@/domains/knowledge/components/reader/SafeMarkdownView';
import { queryKeys } from '@/shared/api/queryKeys';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';

export function ReaderChunksTab({ projectId, documentId }: { projectId: number; documentId: number }) {
  const [page, setPage] = useState(1);

  const chunksQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.chunkPage(projectId, documentId, { page, page_size: 20 }),
    queryFn: () => knowledgeCenterApi.getChunkPage(projectId, documentId, { page, page_size: 20 }),
  });

  if (chunksQuery.isPending) return <LoadingState tip="正在加载技术切片..." />;
  if (chunksQuery.isError) return <ErrorState error={chunksQuery.error} onRetry={chunksQuery.refetch} />;

  const data = chunksQuery.data;
  if (data.items.length === 0) {
    return <EmptyState description="当前文档暂无检索切片" />;
  }

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        原始切片仅供 RAG 检索调试核查，存在滑动窗口重叠，不作为规范化原文展示。
      </Typography.Text>
      {data.items.map((chunk) => (
        <Card
          key={chunk.id}
          size="small"
          style={{ borderColor: 'var(--atp-border)' }}
          title={
            <Space size={6} wrap>
              <Tag>切片 #{chunk.chunk_index}</Tag>
              <Tag>{chunk.chunk_type}</Tag>
              <Tag>代际 v{chunk.index_generation}</Tag>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {formatPageRange(chunk.page_number)}
              </Typography.Text>
              <Tag color={chunk.has_embedding ? 'green' : 'default'}>
                {chunk.has_embedding ? '已向量化' : '仅关键词'}
              </Tag>
              {!chunk.is_active && <Tag color="default">非活跃</Tag>}
              {chunk.section_path && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {chunk.section_path}
                </Typography.Text>
              )}
            </Space>
          }
        >
          <SafeMarkdownView content={chunk.content} compact />
        </Card>
      ))}
      {data.total > data.page_size && (
        <Pagination
          size="small"
          current={page}
          pageSize={data.page_size}
          total={data.total}
          onChange={setPage}
          showTotal={(t) => `共 ${t} 条切片`}
        />
      )}
    </Space>
  );
}

export function ReaderCompareTab({ projectId, documentId }: { projectId: number; documentId: number }) {
  const [fromVersion, setFromVersion] = useState<number>();
  const [toVersion, setToVersion] = useState<number>();

  const versionsQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.versionPage(projectId, documentId, { page: 1, page_size: 30 }),
    queryFn: () => knowledgeCenterApi.getVersionPage(projectId, documentId, { page: 1, page_size: 30 }),
  });

  const versions = useMemo(() => versionsQuery.data?.items ?? [], [versionsQuery.data?.items]);

  useEffect(() => {
    if (versions.length >= 2 && (!fromVersion || !toVersion)) {
      const sorted = [...versions].sort((a, b) => a.version_number - b.version_number);
      setFromVersion(sorted[sorted.length - 2].version_number);
      setToVersion(sorted[sorted.length - 1].version_number);
    }
  }, [versions, fromVersion, toVersion]);

  const compareQuery = useQuery({
    queryKey: queryKeys.knowledgeCenter.compare(projectId, documentId, { fromVersion, toVersion }),
    queryFn: () =>
      knowledgeCenterApi.compareVersions(projectId, documentId, {
        from_version: fromVersion!,
        to_version: toVersion!,
      }),
    enabled: Boolean(fromVersion && toVersion && fromVersion !== toVersion),
  });

  if (versionsQuery.isPending) return <LoadingState tip="正在加载历史版本..." />;
  if (versionsQuery.isError) return <ErrorState error={versionsQuery.error} onRetry={versionsQuery.refetch} />;
  if (versions.length < 2) {
    return <EmptyState description="当前文档仅有 1 个版本，产生新版本后可在此进行双版本对比" />;
  }

  const options = versions.map((v) => ({
    value: v.version_number,
    label: `v${v.version_number} · ${v.change_note || '历史版本'}`,
  }));

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={10}>
      <Space wrap>
        <span>基准版本：</span>
        <Select size="small" style={{ minWidth: 180 }} value={fromVersion} onChange={setFromVersion} options={options} />
        <span>目标版本：</span>
        <Select size="small" style={{ minWidth: 180 }} value={toVersion} onChange={setToVersion} options={options} />
      </Space>

      {fromVersion && toVersion && fromVersion === toVersion ? (
        <Alert type="info" showIcon message="请选择两个不同的版本号进行对比" />
      ) : compareQuery.isPending ? (
        <LoadingState tip="正在计算双版本差异..." />
      ) : compareQuery.isError ? (
        <ErrorState error={compareQuery.error} onRetry={compareQuery.refetch} />
      ) : compareQuery.data ? (
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          <Space wrap size={6}>
            <Tag color={compareQuery.data.changed ? 'blue' : 'default'}>
              {compareQuery.data.changed ? '正文有变更' : '正文无变更'}
            </Tag>
            <Tag color="green">+{compareQuery.data.added_lines} 行</Tag>
            <Tag color="red">-{compareQuery.data.removed_lines} 行</Tag>
            {compareQuery.data.summary_changed && <Tag color="purple">摘要已变化</Tag>}
          </Space>
          {compareQuery.data.truncated && (
            <Alert type="warning" showIcon message="差异内容较长，已按服务端安全边界截断展示。" />
          )}
          <pre
            style={{
              margin: 0,
              padding: 12,
              borderRadius: 'var(--atp-radius-md)',
              background: 'var(--atp-subtle)',
              border: '1px solid var(--atp-border)',
              overflowX: 'auto',
              fontFamily: 'var(--atp-font-mono)',
              fontSize: 12.5,
              lineHeight: 1.55,
              color: 'var(--atp-text)',
            }}
          >
            {compareQuery.data.diff_lines.length > 0
              ? compareQuery.data.diff_lines.join('\n')
              : '两个版本正文内容无差异'}
          </pre>
        </Space>
      ) : null}
    </Space>
  );
}
