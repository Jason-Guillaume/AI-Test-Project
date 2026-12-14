/**
 * 知识文档列表、独立解析/关键词/向量状态、批量维护与切片/版本详情抽屉。
 */
import { DeleteOutlined, ReloadOutlined, RollbackOutlined, SyncOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, List, Popconfirm, Space, Switch, Table, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { KnowledgeDocumentOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface Props {
  projectId: number;
  baseId?: number;
  canEdit: boolean;
  onOpenInReader?: (docId: number) => void;
}

const COVERAGE_COLOR: Record<string, string> = {
  parsed: 'green',
  indexed: 'green',
  skipped_unconfigured: 'default',
  partial: 'orange',
  pending: 'blue',
  failed: 'red',
};

export function KnowledgeDocumentsPanel({ projectId, baseId, canEdit, onOpenInReader }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [activeDoc, setActiveDoc] = useState<KnowledgeDocumentOut>();

  const docsQuery = useQuery({
    queryKey: [...queryKeys.knowledge.documents(projectId), baseId, includeDeleted],
    queryFn: () => knowledgeApi.listDocuments(projectId, baseId, includeDeleted),
    refetchInterval: (q) =>
      q.state.data?.some((d) => ['pending', 'indexing', 'parsing'].includes(d.index_status)) ? 3000 : false,
  });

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

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId) });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
  };

  const reparseMut = useMutation({
    mutationFn: (id: number) => knowledgeApi.reparseDocument(projectId, id),
    onSuccess: () => { message.success('文档重解析完成'); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const reindexMut = useMutation({
    mutationFn: (id: number) => knowledgeApi.reindexDocument(projectId, id),
    onSuccess: () => { message.success('文档重索引完成'); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const retryFailedMut = useMutation({
    mutationFn: () => knowledgeApi.retryFailed(projectId, baseId),
    onSuccess: (res) => { message.success(`已重试 ${String(res.total_retried ?? 0)} 篇失败文档`); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteMut = useMutation({
    mutationFn: (hard: boolean) => knowledgeApi.batchDelete(projectId, selectedIds, hard),
    onSuccess: () => { message.success('批量删除完成'); setSelectedIds([]); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreMut = useMutation({
    mutationFn: () => knowledgeApi.restoreDocuments(projectId, selectedIds),
    onSuccess: () => { message.success('已从回收站恢复并重新激活切片'); setSelectedIds([]); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (docsQuery.isError) return <ErrorState error={docsQuery.error} onRetry={docsQuery.refetch} />;

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
        <Space wrap>
          <span>显示回收站</span>
          <Switch size="small" checked={includeDeleted} onChange={(v) => { setIncludeDeleted(v); setSelectedIds([]); }} />
          {canEdit && (
            <Button size="small" icon={<ReloadOutlined />} loading={retryFailedMut.isPending} onClick={() => retryFailedMut.mutate()}>
              重试失败文档
            </Button>
          )}
        </Space>
        {canEdit && selectedIds.length > 0 && (
          <Space>
            {includeDeleted ? (
              <Button size="small" icon={<RollbackOutlined />} loading={restoreMut.isPending} onClick={() => restoreMut.mutate()}>
                恢复所选 ({selectedIds.length})
              </Button>
            ) : (
              <Popconfirm title={`确认将 ${selectedIds.length} 篇文档移入回收站？`} onConfirm={() => deleteMut.mutate(false)}>
                <Button size="small" danger icon={<DeleteOutlined />} loading={deleteMut.isPending}>
                  批量软删 ({selectedIds.length})
                </Button>
              </Popconfirm>
            )}
          </Space>
        )}
      </Space>

      <Table
        size="small"
        rowKey="id"
        loading={docsQuery.isFetching}
        dataSource={docsQuery.data ?? []}
        scroll={{ x: 960 }}
        rowSelection={canEdit ? { selectedRowKeys: selectedIds, onChange: (keys) => setSelectedIds(keys.map(Number)) } : undefined}
        locale={{ emptyText: <EmptyState description="当前知识库暂无文档，请点击右上角上传或录入文档" /> }}
        columns={[
          {
            title: '文档标题',
            render: (_, item) => (
              <Button type="link" style={{ padding: 0 }} onClick={() => setActiveDoc(item)}>
                {item.title}
              </Button>
            ),
          },
          { title: '类型', dataIndex: 'source_type', width: 90, render: (v: string) => <Tag>{v}</Tag> },
          {
            title: '解析 / 关键词 / 向量',
            width: 240,
            render: (_, d) => (
              <Space size={4} wrap>
                <Tag color={COVERAGE_COLOR[d.parse_status ?? 'pending']}>解析:{d.parse_status ?? 'pending'}</Tag>
                <Tag color={COVERAGE_COLOR[d.keyword_status ?? 'pending']}>词:{d.keyword_status ?? 'pending'}</Tag>
                <Tag color={COVERAGE_COLOR[d.vector_status ?? 'pending']}>
                  向量:{d.vector_status === 'indexed' ? `${d.vector_chunk_count ?? 0}/${d.chunk_count}` : (d.vector_status ?? 'pending')}
                </Tag>
              </Space>
            ),
          },
          { title: '代际', dataIndex: 'index_generation', width: 64, render: (v?: number) => <Tag>v{v ?? 1}</Tag> },
          { title: '状态', dataIndex: 'index_status', width: 92, render: (v: string) => <StatusTag value={v} /> },
          { title: '入库时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
          {
            title: '操作',
            width: 190,
            render: (_, d) => (
              <Space size={4}>
                {onOpenInReader && !d.deleted_at && (
                  <Button size="small" type="link" onClick={() => onOpenInReader(d.id)}>阅读</Button>
                )}
                <Button size="small" type="link" onClick={() => setActiveDoc(d)}>切片</Button>
                {canEdit && !d.deleted_at && (
                  <>
                    <Button size="small" type="link" icon={<SyncOutlined />} loading={reparseMut.isPending} onClick={() => reparseMut.mutate(d.id)}>重解析</Button>
                    <Button size="small" type="link" loading={reindexMut.isPending} onClick={() => reindexMut.mutate(d.id)}>重索引</Button>
                  </>
                )}
              </Space>
            ),
          },
        ]}
      />

      <Drawer
        title={activeDoc?.title ?? '文档与切片详情'}
        width="min(880px, 100vw)"
        open={Boolean(activeDoc)}
        onClose={() => setActiveDoc(undefined)}
      >
        {activeDoc && (
          <Space direction="vertical" style={{ width: '100%' }} size={12}>
            <Descriptions size="small" bordered column={2}>
              <Descriptions.Item label="来源">{activeDoc.source_ref || activeDoc.source_type}</Descriptions.Item>
              <Descriptions.Item label="解析器 / 分块器">{activeDoc.parser_used || '-'} / {activeDoc.chunker_used || '-'}</Descriptions.Item>
              <Descriptions.Item label="代际 / 指纹">v{activeDoc.index_generation ?? 1} · {activeDoc.embedding_fingerprint || '无向量'}</Descriptions.Item>
              <Descriptions.Item label="切片 / 向量数">{activeDoc.chunk_count} / {activeDoc.vector_chunk_count ?? 0}</Descriptions.Item>
              {activeDoc.index_error && <Descriptions.Item label="失败原因" span={2}><Typography.Text type="danger">{activeDoc.index_error}</Typography.Text></Descriptions.Item>}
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
                            <MarkdownViewer content={c.content} />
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
    </Space>
  );
}
