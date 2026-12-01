/**
 * RAG 知识库管理页面：文档入库、解析索引状态、切片预览、检索参数配置与混合召回（向量+关键词+排序）调试。
 * 本页不建设独立 RAG 质量评测页面。
 */
import { PlusOutlined, SearchOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, InputNumber, List, Modal, Space, Table, Tabs, Tag, Typography, Upload } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { knowledgeApi, type KnowledgeSearchHit } from '@/domains/knowledge/api/knowledgeApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ProjectRequiredState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function KnowledgeBasePage() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [createOpen, setCreateOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [topK, setTopK] = useState(5);
  const [hits, setHits] = useState<KnowledgeSearchHit[]>([]);
  const [form] = Form.useForm();

  const docsQuery = useQuery({
    queryKey: queryKeys.knowledge.documents(projectId ?? 0),
    queryFn: () => knowledgeApi.listDocuments(projectId!),
    enabled: Boolean(projectId),
  });

  const createMutation = useMutation({
    mutationFn: (v: { title: string; content: string; source_type?: string }) =>
      knowledgeApi.createDocument(projectId!, v),
    onSuccess: () => {
      message.success('文档已提交并完成切片索引');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const searchMutation = useMutation({
    mutationFn: () => knowledgeApi.search(projectId!, searchQuery.trim(), topK),
    onSuccess: (res) => {
      setHits(res);
      message.success(`检索完成，共召回 ${res.length} 条知识切片`);
    },
    onError: (e) => message.error(getErrorMessage(e, '检索失败')),
  });

  if (!projectId) return <ProjectRequiredState onGoProjects={() => navigate('/workspace/projects')} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="知识库"
        subtitle="项目需求/接口/规范文档入库、切片索引状态管理及向量+关键词混合召回检索调试"
        extra={
          <Space>
            <Upload
              showUploadList={false}
              accept=".md,.txt,.json,.yaml,.yml"
              beforeUpload={(file) => {
                void file.text().then((content) => {
                  createMutation.mutate({ title: file.name, content, source_type: 'file_upload' });
                });
                return false;
              }}
            >
              <Button icon={<UploadOutlined />}>上传文本/MD</Button>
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
              children: (
                <Table
                  size="small"
                  rowKey="id"
                  loading={docsQuery.isFetching}
                  dataSource={docsQuery.data ?? []}
                  columns={[
                    { title: '文档标题', dataIndex: 'title' },
                    { title: '来源类型', dataIndex: 'source_type', width: 120, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '切片数', dataIndex: 'chunk_count', width: 90 },
                    { title: '索引状态', dataIndex: 'status', width: 100, render: (v: string) => <StatusTag value={v} /> },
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
                      <span style={{ fontSize: 12.5, color: '#475569' }}>Top K:</span>
                      <InputNumber min={1} max={20} value={topK} onChange={(v) => setTopK(v ?? 5)} style={{ width: 72 }} />
                    </Space>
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
                                {hit.source ? <Tag>{hit.source}</Tag> : null}
                              </Space>
                              <Space size={6}>
                                {typeof hit.score === 'number' ? <Tag color="geekblue">综合分 {hit.score.toFixed(3)}</Tag> : null}
                                {typeof hit.vector_score === 'number' ? <Tag color="purple">向量 {hit.vector_score.toFixed(3)}</Tag> : null}
                                {typeof hit.keyword_score === 'number' ? <Tag color="cyan">关键词 {hit.keyword_score.toFixed(3)}</Tag> : null}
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

      <Modal
        title="录入知识文档"
        open={createOpen}
        width={640}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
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
