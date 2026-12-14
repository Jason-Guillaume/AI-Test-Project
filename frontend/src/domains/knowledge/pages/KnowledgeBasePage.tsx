/**
 * 项目知识中心页面（Knowledge Center）：
 * 5 标签页：知识概览、知识浏览、文档管理、检索调试、知识配置；
 * 统一管理 URL 同步状态、显式 'all' 知识库哨兵、默认只读角色兜底与批量摘要回填入口。
 */
import { FolderAddOutlined, PlusOutlined, ThunderboltOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Select, Space, Tabs } from 'antd';
import { useEffect, useState } from 'react';
import { knowledgeApi } from '@/domains/knowledge/api/knowledgeApi';
import { KnowledgeDocumentsPanel } from '@/domains/knowledge/components/KnowledgeDocumentsPanel';
import { KnowledgeRetrievalPanel } from '@/domains/knowledge/components/KnowledgeRetrievalPanel';
import { KnowledgeSettingsPanel } from '@/domains/knowledge/components/KnowledgeSettingsPanel';
import { KnowledgeUploadModal } from '@/domains/knowledge/components/KnowledgeUploadModal';
import { KnowledgeOverviewPanel } from '@/domains/knowledge/components/overview/KnowledgeOverviewPanel';
import { KnowledgeBrowserPanel } from '@/domains/knowledge/components/reader/KnowledgeBrowserPanel';
import { SummaryBackfillModal } from '@/domains/knowledge/components/summary/SummaryBackfillModal';
import {
  type KnowledgeCenterTab,
  useKnowledgeUrlState,
} from '@/domains/knowledge/hooks/useKnowledgeUrlState';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const EDITABLE_ROLES = new Set(['owner', 'tester', 'admin']);

export function KnowledgeBasePage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId, currentProject } = useWorkspace();
  const urlState = useKnowledgeUrlState(projectId);

  const [topicFilter, setTopicFilter] = useState<string | undefined>();
  const [createDocOpen, setCreateDocOpen] = useState(false);
  const [createKbOpen, setCreateKbOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [backfillOpen, setBackfillOpen] = useState(false);
  const [docForm] = Form.useForm();
  const [kbForm] = Form.useForm();

  // 安全默认：未知或未就绪的项目角色默认按 viewer（只读）处理
  const effectiveRole = (currentProject as { effective_role?: string } | null)?.effective_role ?? 'viewer';
  const canEdit = EDITABLE_ROLES.has(effectiveRole);

  useEffect(() => {
    setTopicFilter(undefined);
  }, [projectId]);

  const basesQuery = useQuery({
    queryKey: ['project', projectId, 'knowledge-bases'],
    queryFn: () => knowledgeApi.listBases(projectId!),
    enabled: Boolean(projectId),
  });

  // 仅当 URL 未设置 base（baseMode === 'unset'）时应用默认知识库；用户显式选 'all' 时绝不回弹
  const { baseMode, applyDefaultBaseIfUnset } = urlState;
  useEffect(() => {
    const list = basesQuery.data ?? [];
    if (list.length > 0 && baseMode === 'unset') {
      const def = list.find((b) => b.is_default) ?? list[0];
      applyDefaultBaseIfUnset(def.id);
    }
  }, [basesQuery.data, baseMode, applyDefaultBaseIfUnset]);

  const activeBase = (basesQuery.data ?? []).find((b) => b.id === urlState.baseId);

  useRegisterPageContext(
    {
      resource_type: urlState.docId ? 'knowledge_document' : 'knowledge_base',
      resource_ids: urlState.docId ? [urlState.docId] : urlState.baseId ? [urlState.baseId] : [],
      allowed_actions: canEdit ? ['read', 'propose_draft'] : ['read'],
      summary: urlState.docId
        ? `知识文档 #${urlState.docId}${urlState.sectionId ? ` / 章节 #${urlState.sectionId}` : ''}`
        : activeBase
          ? `知识库「${activeBase.name}」`
          : '项目全部知识库',
    },
    [urlState.baseId, urlState.docId, urlState.sectionId, activeBase?.name, canEdit],
  );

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
      urlState.setBase(created.id);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-bases'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const createDocMut = useMutation({
    mutationFn: (v: { title: string; content: string; source_type?: string }) =>
      knowledgeApi.createDocument(projectId!, { ...v, knowledge_base_id: urlState.baseId }),
    onSuccess: (created) => {
      const status = created.index_status || 'pending';
      if (status === 'indexed') {
        message.success('文档已录入并完成索引');
      } else if (status === 'failed') {
        message.warning(`文档已录入，但索引失败：${created.index_error || '请在文档管理查看详情'}`);
      } else {
        message.info(`文档已录入，当前索引状态：${status}`);
      }
      setCreateDocOpen(false);
      docForm.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledge.documents(projectId!) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCenter.all(projectId!) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'knowledge-health'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (!projectId) return <ProjectRequiredState />;

  const baseOptions = [
    { value: 'all' as const, label: '全部知识库' },
    ...(basesQuery.data ?? []).map((b) => ({
      value: b.id,
      label: `${b.name}${b.rebuild_required ? '（待重建）' : ''}`,
    })),
  ];

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="知识中心"
        subtitle="结构化知识阅读、证据级 AI 摘要审核、文档切片治理与混合召回调试"
        extra={
          <Space wrap>
            <Select<number | 'all'>
              aria-label="知识库范围"
              value={urlState.baseSelectValue}
              style={{ minWidth: 190 }}
              loading={basesQuery.isPending}
              onChange={(next) => urlState.setBase(next)}
              options={baseOptions}
            />
            {canEdit && (
              <>
                <Button icon={<ThunderboltOutlined />} onClick={() => setBackfillOpen(true)}>
                  摘要回填
                </Button>
                <Button icon={<FolderAddOutlined />} onClick={() => setCreateKbOpen(true)}>
                  新建知识库
                </Button>
                <Button icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>
                  上传文档
                </Button>
                <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateDocOpen(true)}>
                  录入文档
                </Button>
              </>
            )}
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          activeKey={urlState.tab}
          onChange={(k) => urlState.setTab(k as KnowledgeCenterTab)}
          items={[
            {
              key: 'overview',
              label: '知识概览',
              children: (
                <KnowledgeOverviewPanel
                  projectId={projectId}
                  baseId={urlState.baseId}
                  baseName={activeBase?.name}
                  canEdit={canEdit}
                  onSelectTopic={(cat) => {
                    setTopicFilter(cat);
                    urlState.setTab('browse');
                  }}
                  onOpenDocument={(docId) => urlState.openBrowseWithDocument(docId)}
                  onOpenBackfill={() => setBackfillOpen(true)}
                />
              ),
            },
            {
              key: 'browse',
              label: '知识浏览',
              children: (
                <KnowledgeBrowserPanel
                  projectId={projectId}
                  baseId={urlState.baseId}
                  initialCategory={topicFilter}
                  docId={urlState.docId}
                  version={urlState.version}
                  sectionId={urlState.sectionId}
                  canEdit={canEdit}
                  onSelectDocument={urlState.selectDocument}
                  onSelectSection={urlState.selectSection}
                  onSelectEvidenceId={urlState.selectEvidence}
                />
              ),
            },
            {
              key: 'documents',
              label: '文档管理',
              children: (
                <KnowledgeDocumentsPanel
                  projectId={projectId}
                  baseId={urlState.baseId}
                  canEdit={canEdit}
                  onOpenInReader={(docId) => urlState.openBrowseWithDocument(docId)}
                />
              ),
            },
            {
              key: 'retrieval',
              label: '检索调试',
              children: (
                <KnowledgeRetrievalPanel
                  projectId={projectId}
                  baseId={urlState.baseId}
                  onOpenInReader={(docId, ver, secId) =>
                    urlState.selectDocument(docId, {
                      version: ver,
                      sectionId: secId ?? undefined,
                      openBrowse: true,
                    })
                  }
                />
              ),
            },
            {
              key: 'settings',
              label: '知识配置',
              children: (
                <KnowledgeSettingsPanel projectId={projectId} base={activeBase} canEdit={canEdit} />
              ),
            },
          ]}
        />
      </Card>

      <KnowledgeUploadModal
        projectId={projectId}
        baseId={urlState.baseId}
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
      />

      <SummaryBackfillModal
        projectId={projectId}
        baseId={urlState.baseId}
        baseName={activeBase?.name}
        open={backfillOpen}
        onClose={() => setBackfillOpen(false)}
      />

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
