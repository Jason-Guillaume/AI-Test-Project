/**
 * 知识文档切片溯源与版本历史抽屉。
 */
import { useQuery } from '@tanstack/react-query';
import { Descriptions, Drawer, List, Space, Table, Tabs, Tag, Typography } from 'antd';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import type { KnowledgeDocumentOut } from '@/shared/api/types';
import { SafeMarkdownView } from '@/domains/knowledge/components/reader/SafeMarkdownView';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface Props {
  projectId: number;
  activeDoc?: KnowledgeDocumentOut;
  onClose: () => void;
}

export function KnowledgeDocumentDetailDrawer({ projectId, activeDoc, onClose }: Props) {
  const versionQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-versions', activeDoc?.id],
    queryFn: () => knowledgeApi.listVersions(projectId, activeDoc!.id),
    enabled: Boolean(activeDoc),
  });

  const chunksQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-chunks', activeDoc?.id],
    queryFn: () => knowledgeApi.listChunks(projectId, activeDoc!.id),
    enabled: Boolean(activeDoc),
  });

  return (
    <Drawer
      title={activeDoc?.title ?? '文档与切片详情'}
      width="min(880px, 100vw)"
      open={Boolean(activeDoc)}
      onClose={onClose}
    >
      {activeDoc && (
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Descriptions size="small" bordered column={2}>
            <Descriptions.Item label="来源">{activeDoc.source_ref || activeDoc.source_type}</Descriptions.Item>
            <Descriptions.Item label="解析器 / 分块器">{activeDoc.parser_used || '-'} / {activeDoc.chunker_used || '-'}</Descriptions.Item>
            <Descriptions.Item label="代际 / 指纹">v{activeDoc.index_generation ?? 1} · {activeDoc.embedding_fingerprint || '无向量'}</Descriptions.Item>
            <Descriptions.Item label="切片 / 向量数">{activeDoc.chunk_count} / {activeDoc.vector_chunk_count ?? 0}</Descriptions.Item>
            {activeDoc.index_error && (
              <Descriptions.Item label="失败原因" span={2}>
                <Typography.Text type="danger">{activeDoc.index_error}</Typography.Text>
              </Descriptions.Item>
            )}
          </Descriptions>
          <Tabs
            items={[
              {
                key: 'chunks',
                label: `切片溯源 (${chunksQuery.data?.length ?? 0})`,
                children: (
                  <List
                    size="small"
                    bordered
                    loading={chunksQuery.isFetching}
                    dataSource={chunksQuery.data ?? []}
                    renderItem={(c) => (
                      <List.Item>
                        <Space direction="vertical" style={{ width: '100%' }} size={4}>
                          <Space wrap>
                            <Tag color="blue">#{c.chunk_index}</Tag>
                            <Tag>{c.chunk_type}</Tag>
                            <Tag color="purple">{c.token_count} tok</Tag>
                            {c.page_number ? <Tag>p.{c.page_number}</Tag> : null}
                            {c.section_path ? <Typography.Text type="secondary">{c.section_path}</Typography.Text> : null}
                            {c.embedding_dim ? <Tag color="green">{c.embedding_dim}d · {c.embedding_model}</Tag> : <Tag>仅关键词</Tag>}
                          </Space>
                          <SafeMarkdownView content={c.content} compact />
                        </Space>
                      </List.Item>
                    )}
                  />
                ),
              },
              {
                key: 'versions',
                label: `版本历史 (${versionQuery.data?.length ?? 0})`,
                children: (
                  <Table
                    size="small"
                    rowKey="id"
                    loading={versionQuery.isFetching}
                    dataSource={versionQuery.data ?? []}
                    columns={[
                      { title: '版本', dataIndex: 'version_number', width: 70 },
                      { title: '切片数', dataIndex: 'chunk_count', width: 80 },
                      { title: '状态', dataIndex: 'index_status', width: 90, render: (v: string) => <StatusTag value={v} /> },
                      { title: '变更说明', dataIndex: 'change_note' },
                      { title: '时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
                    ]}
                  />
                ),
              },
            ]}
          />
        </Space>
      )}
    </Drawer>
  );
}
