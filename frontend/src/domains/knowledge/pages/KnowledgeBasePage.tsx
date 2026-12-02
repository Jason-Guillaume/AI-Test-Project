/**
 * RAG 知识库管理页面：文档入库、解析索引状态、切片预览、检索参数配置与混合召回（向量+关键词+排序）调试。
 * 本页不建设独立 RAG 质量评测页面。
 */
import { PlusOutlined, SearchOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Descriptions, Drawer, Form, Input, InputNumber, List, Modal, Select, Space, Switch, Table, Tabs, Tag, Typography, Upload } from 'antd';
import { useState } from 'react';
import { knowledgeApi, type KnowledgeSearchHit } from '@/domains/knowledge/api/knowledgeApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { KnowledgeDocumentOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { usePageContext, useRegisterPageContext } from '@/shared/context/PageContext';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function KnowledgeBasePage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const { addExtraRef, setPanelOpen } = usePageContext();

  const [document, setDocument] = useState<KnowledgeDocumentOut>();
  const [baseId, setBaseId] = useState<number>();
  const [rerank, setRerank] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [topK, setTopK] = useState(5);
  const [hits, setHits] = useState<KnowledgeSearchHit[]>([]);
  const [form] = Form.useForm();

  useRegisterPageContext(
    {
      resource_type: 'knowledge_base',
      resource_ids: baseId ? [baseId] : [],
      allowed_actions: ['read', 'propose_draft'],
      summary: baseId ? `知识库 #${baseId} 混合检索与切片引用` : '项目全部知识库',
    },
    [baseId],
  );

  const basesQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-bases'],
    queryFn: () => knowledgeApi.listBases(projectId!),
    enabled: Boolean(projectId),
  });
  const versionQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-versions', document?.id],
    queryFn: () => knowledgeApi.listVersions(projectId!, document!.id),
    enabled: Boolean(projectId && document),
  });
  const docsQuery = useQuery({
    queryKey: [...queryKeys.knowledge.documents(projectId ?? 0), baseId],
    queryFn: () => knowledgeApi.listDocuments(projectId!, baseId),
    refetchInterval: (query) => query.state.data?.some((item) => ['pending', 'indexing', 'parsing'].includes(item.index_status)) ? 3000 : false,
    enabled: Boolean(projectId),
  });

  const createMutation = useMutation({
    mutationFn: (v: { title: string; content: string; source_type?: string }) =>
      knowledgeApi.createDocument(projectId!, { ...v, knowledge_base_id: baseId }),
    onSuccess: () => {
      message.success('文档已录入');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => knowledgeApi.uploadDocument(projectId!, file, baseId),
    onSuccess: () => {
      message.success('文件已上传，索引进度可在文档列表查看');
      return queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
    },
    onError: (error) => message.error(getErrorMessage(error)),
  });

  const searchMutation = useMutation({
    mutationFn: () => knowledgeApi.search(projectId!, searchQuery.trim(), topK, baseId, rerank),
    onSuccess: (res) => {
      setHits(res);
      message.success(`检索完成，共召回 ${res.length} 条知识切片`);
    },
    onError: (e) => message.error(getErrorMessage(e, '检索失败')),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="知识库"
        subtitle="项目需求/接口/规范文档入库、切片索引状态管理及向量+关键词混合召回检索调试"
        extra={
          <Space wrap>
            <Select aria-label="知识库范围" placeholder="全部知识库" allowClear value={baseId}
              style={{ minWidth: 160 }} loading={basesQuery.isPending}
              onChange={(next) => { setBaseId(next); setHits([]); }}
              options={(basesQuery.data ?? []).map((base) => ({ value: base.id, label: base.name }))} />
            <Upload
              showUploadList={false}
              accept=".md,.txt,.json,.yaml,.yml,.pdf,.docx"
              beforeUpload={(file) => {
                uploadMutation.mutate(file);
                return false;
              }}
            >
              <Button icon={<UploadOutlined />} loading={uploadMutation.isPending}>上传文档</Button>
            </Upload>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              录入知识文档
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'docs',
              label: `知识文档 (${docsQuery.data?.length ?? 0})`,
              children: docsQuery.isError ? <ErrorState error={docsQuery.error} onRetry={docsQuery.refetch} /> : (
                <Table
                  size="small"
                  rowKey="id"
                  loading={docsQuery.isFetching}
                  dataSource={docsQuery.data ?? []}
                  columns={[
                    { title: '文档标题', render: (_, item) => <Button type="link" onClick={() => setDocument(item)}>{item.title}</Button> },
                    { title: '来源类型', dataIndex: 'source_type', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '切片数', dataIndex: 'chunk_count', width: 90 },
                    { title: '索引状态', dataIndex: 'index_status', width: 100, render: (v: string) => <StatusTag value={v} /> },
                    { title: '入库时间', dataIndex: 'created_at', width: 165, render: (v: string) => formatDateTime(v) },
                  ]}
                />
              ),
            },
            {
              key: 'retrieval',
              label: '混合检索调试（向量 + 关键词）',
              children: (
                <Space direction="vertical" style={{ width: '100%' }} size={12}>
                  <Space wrap style={{ width: '100%' }}>
                    <Input
                      placeholder="输入业务问题或接口关键字，验证混合召回排序..."
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      onPressEnter={() => {
                        if (searchQuery.trim()) searchMutation.mutate();
                      }}
                      style={{ width: 420, maxWidth: '100%' }}
                    />
                    <Space size={6}>
                      <span>召回数量</span>
                      <InputNumber min={1} max={20} value={topK} onChange={(v) => setTopK(v ?? 5)} style={{ width: 72 }} />
                    </Space>
                    <Space><span>重排</span><Switch aria-label="检索重排" checked={rerank} onChange={setRerank} /></Space>
                    <Button
                      type="primary"
                      icon={<SearchOutlined />}
                      disabled={!searchQuery.trim()}
                      loading={searchMutation.isPending}
                      onClick={() => searchMutation.mutate()}
                    >
                      执行检索
                    </Button>
                  </Space>

                  {hits.length === 0 ? (
                    <EmptyState description="输入查询词后点击「执行检索」，查看真实向量召回、关键词召回与综合排序分" />
                  ) : (
                    <List
                      bordered
                      size="small"
                      dataSource={hits}
                      renderItem={(hit, idx) => (
                        <List.Item>
                          <Space direction="vertical" style={{ width: '100%' }} size={6}>
                            <Space wrap style={{ justifyContent: 'space-between', width: '100%' }}>
                              <Space>
                                <Tag color="blue">#{hit.rank ?? idx + 1}</Tag>
                                <Typography.Text strong>{hit.title || `文档 #${hit.document_id ?? '-'}`}</Typography.Text>
                                {(hit.source_ref || hit.source) && <Tag>{hit.source_ref || hit.source}</Tag>}
                              </Space>
                              <Space size={6}>
                                {typeof hit.score === 'number' ? <Tag color="geekblue">综合分 {hit.score.toFixed(3)}</Tag> : null}
                                {typeof hit.vector_score === 'number' ? <Tag color="purple">向量 {hit.vector_score.toFixed(3)}</Tag> : null}
                                {typeof hit.keyword_score === 'number' ? <Tag color="cyan">关键词 {hit.keyword_score.toFixed(3)}</Tag> : null}
                                <Button
                                  size="small"
                                  onClick={() => {
                                    addExtraRef({
                                      key: `kb-${hit.document_id ?? idx}-${idx}`,
                                      resource_type: 'knowledge_document',
                                      resource_id: hit.document_id,
                                      label: hit.title || `文档 #${hit.document_id ?? idx + 1}`,
                                    });
                                    setPanelOpen(true);
                                    message.success('已引用该知识切片至 SuperAgent 上下文');
                                  }}
                                >
                                  引用到 AI 任务
                                </Button>
                              </Space>
                            </Space>
                            <MarkdownViewer content={hit.content || hit.chunk_text || ''} />
                          </Space>
                        </List.Item>
                      )}
                    />
                  )}
                </Space>
              ),
            },
          ]}
        />
      </Card>

      <Drawer title={document?.title ?? '文档详情'} width="min(840px, 100vw)" open={Boolean(document)} onClose={() => setDocument(undefined)}>
        {document && <div className="atp-page-shell">
          <Descriptions size="small" column={2}>
            <Descriptions.Item label="来源">{document.source_ref || document.source_type}</Descriptions.Item>
            <Descriptions.Item label="索引状态"><StatusTag value={document.index_status} /></Descriptions.Item>
            <Descriptions.Item label="切片数量">{document.chunk_count}</Descriptions.Item>
            <Descriptions.Item label="当前版本">{document.current_version}</Descriptions.Item>
            {document.index_error && <Descriptions.Item label="索引错误" span={2}>{document.index_error}</Descriptions.Item>}
          </Descriptions>
          {versionQuery.isError ? <ErrorState error={versionQuery.error} onRetry={versionQuery.refetch} /> : (
            <Table size="small" rowKey="id" loading={versionQuery.isFetching} dataSource={versionQuery.data}
              columns={[
                { title: '版本', dataIndex: 'version_number' },
                { title: '切片数量', dataIndex: 'chunk_count' },
                { title: '变更说明', dataIndex: 'change_note' },
                { title: '创建时间', dataIndex: 'created_at', render: (value: string) => formatDateTime(value) },
              ]} />
          )}
        </div>}
      </Drawer>

      <Modal
        title="录入知识文档"
        open={createOpen}
        width={640}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="title" label="文档标题" rules={[{ required: true, message: '请输入文档标题' }]}>
            <Input placeholder="例如：订单状态机与逆向退款业务规范" />
          </Form.Item>
          <Form.Item name="content" label="正文内容（支持 Markdown）" rules={[{ required: true, message: '请输入正文内容' }]}>
            <Input.TextArea rows={8} placeholder="粘贴需求文档、接口规范或测试策略..." />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
