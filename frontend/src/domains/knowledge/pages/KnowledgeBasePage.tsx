/**
 * RAG 知识库管理页面：文档与切片、混合检索诊断与策略对比、知识库模型与分块设置。
 */
import { FolderAddOutlined, PlusOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Select, Space, Tabs, Upload } from 'antd';
import { useEffect, useState } from 'react';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import { KnowledgeDocumentsPanel } from '@/domains/knowledge/components/KnowledgeDocumentsPanel';
import { KnowledgeRetrievalPanel } from '@/domains/knowledge/components/KnowledgeRetrievalPanel';
import { KnowledgeSettingsPanel } from '@/domains/knowledge/components/KnowledgeSettingsPanel';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function KnowledgeBasePage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId, currentProject } = useWorkspace();
  const [baseId, setBaseId] = useState<number>();
  const [createDocOpen, setCreateDocOpen] = useState(false);
  const [createKbOpen, setCreateKbOpen] = useState(false);
  const [docForm] = Form.useForm();
  const [kbForm] = Form.useForm();

  // 当前项目角色（viewer 仅只读，tester/owner 可编辑配置与上传）
  const effectiveRole = (currentProject as { effective_role?: string } | null)?.effective_role ?? 'tester';
  const canEdit = effectiveRole !== 'viewer';

  useRegisterPageContext(
    {
      resource_type: 'knowledge_base',
      resource_ids: baseId ? [baseId] : [],
      allowed_actions: canEdit ? ['read', 'propose_draft'] : ['read'],
      summary: baseId ? `知识库 #${baseId} 混合检索与切片引用` : '项目全部知识库',
    },
    [baseId, canEdit],
  );

  const basesQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-bases'],
    queryFn: () => knowledgeApi.listBases(projectId!),
    enabled: Boolean(projectId),
  });

  useEffect(() => {
    const list = basesQuery.data ?? [];
    if (list.length > 0 && !baseId) {
      const def = list.find((b) => b.is_default) ?? list[0];
      setBaseId(def.id);
    }
  }, [basesQuery.data, baseId]);

  const activeBase = (basesQuery.data ?? []).find((b) => b.id === baseId);

  const createKbMut = useMutation({
    mutationFn: (v: { name: string; category?: string; description?: string }) =>
      knowledgeApi.createBase(projectId!, {
        name: v.name,
        category: v.category ?? 'general',
        description: v.description ?? '',
        authorized_asset_types: [],
        is_default: false,
      }),
    onSuccess: (created) => {
      message.success(`知识库「${created.name}」已创建`);
      setCreateKbOpen(false);
      kbForm.resetFields();
      setBaseId(created.id);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-bases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createDocMut = useMutation({
    mutationFn: (v: { title: string; content: string; source_type?: string }) =>
      knowledgeApi.createDocument(projectId!, { ...v, knowledge_base_id: baseId }),
    onSuccess: () => {
      message.success('文档已录入并完成索引');
      setCreateDocOpen(false);
      docForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const uploadMut = useMutation({
    mutationFn: (file: File) => knowledgeApi.uploadDocument(projectId!, file, baseId),
    onSuccess: () => {
      message.success('文件已上传并提交持久化索引队列');
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="知识库"
        subtitle="项目需求/接口/规范文档解析分块、模型健康诊断、安全代际重建与混合召回调试"
        extra={
          <Space wrap>
            <Select
              aria-label="知识库范围"
              placeholder="全部知识库"
              allowClear
              value={baseId}
              style={{ minWidth: 180 }}
              loading={basesQuery.isPending}
              onChange={(next) => setBaseId(next)}
              options={(basesQuery.data ?? []).map((b) => ({
                value: b.id,
                label: `${b.name}${b.rebuild_required ? '（待重建）' : ''}`,
              }))}
            />
            {canEdit && (
              <>
                <Button icon={<FolderAddOutlined />} onClick={() => setCreateKbOpen(true)}>新建知识库</Button>
                <Upload
                  showUploadList={false}
                  accept=".md,.txt,.json,.yaml,.yml,.pdf,.docx,.xlsx,.csv"
                  beforeUpload={(file) => { uploadMut.mutate(file); return false; }}
                >
                  <Button icon={<UploadOutlined />} loading={uploadMut.isPending}>上传文档</Button>
                </Upload>
                <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateDocOpen(true)}>录入文档</Button>
              </>
            )}
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'docs',
              label: '文档与切片',
              children: <KnowledgeDocumentsPanel projectId={projectId} baseId={baseId} canEdit={canEdit} />,
            },
            {
              key: 'retrieval',
              label: '检索诊断与策略对比',
              children: <KnowledgeRetrievalPanel projectId={projectId} baseId={baseId} />,
            },
            {
              key: 'settings',
              label: '知识库配置',
              children: <KnowledgeSettingsPanel projectId={projectId} base={activeBase} canEdit={canEdit} />,
            },
          ]}
        />
      </Card>

      <Modal title="新建项目知识库" open={createKbOpen} onCancel={() => setCreateKbOpen(false)} onOk={() => kbForm.submit()} confirmLoading={createKbMut.isPending} destroyOnHidden>
        <Form form={kbForm} layout="vertical" onFinish={(v) => createKbMut.mutate(v)}>
          <Form.Item name="name" label="知识库名称" rules={[{ required: true, message: '请输入知识库名称' }]}>
            <Input placeholder="例如：订单规则与支付风控规范" />
          </Form.Item>
          <Form.Item name="category" label="业务分类" initialValue="general">
            <Select options={[
              { value: 'general', label: '通用知识' }, { value: 'requirement', label: '需求规范' },
              { value: 'api_doc', label: '接口契约' }, { value: 'business_doc', label: '业务规则' },
              { value: 'test_standard', label: '测试标准' }, { value: 'defect', label: '缺陷复盘' },
            ]} />
          </Form.Item>
          <Form.Item name="description" label="描述"><Input.TextArea rows={3} /></Form.Item>
        </Form>
      </Modal>

      <Modal title="录入知识文档" open={createDocOpen} width={640} onCancel={() => setCreateDocOpen(false)} onOk={() => docForm.submit()} confirmLoading={createDocMut.isPending} destroyOnHidden>
        <Form form={docForm} layout="vertical" onFinish={(v) => createDocMut.mutate(v)}>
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
