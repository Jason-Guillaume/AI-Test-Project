/**
 * 知识文档列表、独立解析/关键词/向量状态、批量维护与切片/版本详情抽屉。
 */
import { DeleteOutlined, ReloadOutlined, RollbackOutlined, SyncOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Switch, Table, Tag } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import { KnowledgeDocumentDetailDrawer } from '@/domains/knowledge/components/KnowledgeDocumentDetailDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { KnowledgeDocumentOut } from '@/shared/api/types';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface Props {
  projectId: number;
  baseId?: number;
  baseName?: string;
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

export function KnowledgeDocumentsPanel({ projectId, baseId, baseName, canEdit, onOpenInReader }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [activeDoc, setActiveDoc] = useState<KnowledgeDocumentOut>();

  // 范围切换时立即清空选中与详情抽屉，防止跨库误删或误恢复
  useEffect(() => {
    setSelectedIds([]);
    setActiveDoc(undefined);
  }, [projectId, baseId, includeDeleted]);

  const docsQuery = useQuery({
    queryKey: [...queryKeys.knowledge.documents(projectId), baseId, includeDeleted],
    queryFn: () => knowledgeApi.listDocuments(projectId, baseId, includeDeleted),
    refetchInterval: (q) =>
      q.state.data?.some((d) => ['pending', 'indexing', 'parsing'].includes(d.index_status)) ? 3000 : false,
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

  const validSelectedDocs = useMemo(
    () => (docsQuery.data ?? []).filter((d) => selectedIds.includes(d.id)),
    [docsQuery.data, selectedIds],
  );
  const validSelectedIds = useMemo(() => validSelectedDocs.map((d) => d.id), [validSelectedDocs]);
  const scopeLabel = baseName ? `知识库「${baseName}」` : '项目全部知识库';
  const selectedPreview = validSelectedDocs.slice(0, 2).map((d) => `《${d.title}》`).join('、');

  const deleteMut = useMutation({
    mutationFn: (payload: { ids: number[]; scopeBaseId?: number; hard: boolean }) =>
      knowledgeApi.batchDelete(projectId, payload.ids, payload.hard, payload.scopeBaseId),
    onSuccess: () => { message.success('批量删除完成'); setSelectedIds([]); refresh(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const restoreMut = useMutation({
    mutationFn: (payload: { ids: number[]; scopeBaseId?: number }) =>
      knowledgeApi.restoreDocuments(projectId, payload.ids, payload.scopeBaseId),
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
        {canEdit && validSelectedIds.length > 0 && (
          <Space>
            {includeDeleted ? (
              <Popconfirm
                title={`确认恢复 ${scopeLabel} 中 ${validSelectedIds.length} 篇文档（${selectedPreview}${validSelectedIds.length > 2 ? ' 等' : ''}）？`}
                onConfirm={() => restoreMut.mutate({ ids: [...validSelectedIds], scopeBaseId: baseId })}
              >
                <Button size="small" icon={<RollbackOutlined />} loading={restoreMut.isPending}>
                  恢复所选 ({validSelectedIds.length})
                </Button>
              </Popconfirm>
            ) : (
              <Popconfirm
                title={`确认将 ${scopeLabel} 中 ${validSelectedIds.length} 篇文档（${selectedPreview}${validSelectedIds.length > 2 ? ' 等' : ''}）移入回收站？`}
                onConfirm={() => deleteMut.mutate({ ids: [...validSelectedIds], scopeBaseId: baseId, hard: false })}
              >
                <Button size="small" danger icon={<DeleteOutlined />} loading={deleteMut.isPending}>
                  批量软删 ({validSelectedIds.length})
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
        rowSelection={canEdit ? { selectedRowKeys: validSelectedIds, onChange: (keys) => setSelectedIds(keys.map(Number)) } : undefined}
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

      <KnowledgeDocumentDetailDrawer
        projectId={projectId}
        activeDoc={activeDoc}
        onClose={() => setActiveDoc(undefined)}
      />
    </Space>
  );
}
