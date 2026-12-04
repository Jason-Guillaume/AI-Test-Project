/**
 * 系统管理后台 - 模型管理页面（ARTEX 风格卡片/列表双视图 + 连通性测试 + 详情抽屉）。
 */
import { ApiOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Form, Input, InputNumber, Modal, Select, Space, Switch, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, CHAT_ROUTING_TAG_LABELS, CHAT_ROUTING_TAG_OPTIONS } from '@/domains/admin-ai/api/adminAiApi';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { AiAssetCatalogView, type AiCatalogItem } from '@/domains/admin-ai/components/AiAssetCatalogView';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ModelConfigOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type ModelRow = ModelConfigOut & AiCatalogItem;

export function ModelsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { organizations, orgId, setOrgId } = useWorkspace();
  const activeOrgId = orgId ?? organizations[0]?.id ?? 0;

  const [createOpen, setCreateOpen] = useState(false);
  const [kindFilter, setKindFilter] = useState<string>('all');
  const [form] = Form.useForm();
  const selectedKind = (Form.useWatch('model_kind', form) as 'chat' | 'embedding' | 'rerank' | undefined) ?? 'chat';

  const modelsQuery = useQuery({
    queryKey: queryKeys.admin.models(activeOrgId),
    queryFn: () => adminAiApi.listModels(activeOrgId),
    enabled: Boolean(activeOrgId),
  });

  const createMutation = useMutation({
    mutationFn: (v: {
      name: string;
      provider: 'openai_compatible' | 'anthropic' | 'domestic' | 'tei' | 'test_double';
      model_kind: 'chat' | 'embedding' | 'rerank';
      routing_tags?: string[];
      model_id: string;
      base_url: string;
      api_key: string;
      is_default?: boolean;
      timeout_seconds?: number;
    }) => {
      const isChat = (v.model_kind ?? 'chat') === 'chat';
      return adminAiApi.createModel(activeOrgId, {
        name: v.name,
        provider: v.provider,
        model_kind: v.model_kind ?? 'chat',
        routing_tags: isChat ? (v.routing_tags ?? []) : [],
        model_id: v.model_id,
        base_url: v.base_url,
        api_key: v.api_key,
        supports_streaming: isChat,
        supports_tool_calling: isChat,
        supports_structured_output: isChat,
        context_window: 32768,
        max_output_tokens: 4096,
        temperature: 0.2,
        top_p: 1,
        max_tokens: 4096,
        timeout_seconds: v.timeout_seconds ?? 60,
        max_retries: 2,
        input_price_per_1k: 0,
        output_price_per_1k: 0,
        is_default: Boolean(v.is_default),
        is_active: true,
      });
    },
    onSuccess: () => {
      message.success('模型配置已保存（API Key 已加密落库）');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.models(activeOrgId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, active }: { id: number; active: boolean }) =>
      httpClient.post(`/organizations/${activeOrgId}/models/${id}/toggle`, null, { params: { is_active: active } }),
    onSuccess: () => {
      message.success('模型启用状态已更新');
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.models(activeOrgId) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const testMutation = useMutation({
    mutationFn: (modelId: number) => adminAiApi.testModel(activeOrgId, modelId),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.models(activeOrgId) });
      if (res.ok) message.success(String(res.detail || '模型能力探针通过'));
      else message.error(String(res.detail || '模型能力探针失败'));
    },
    onError: (e) => message.error(getErrorMessage(e, '连通性探测失败')),
  });

  const catalogItems = useMemo<ModelRow[]>(
    () =>
      (modelsQuery.data ?? [])
        .filter((m) => kindFilter === 'all' || m.model_kind === kindFilter)
        .map((m) => {
          const probe = (m.capability_probe_json ?? {}) as Record<string, unknown>;
          const dimTag = typeof probe.dimension === 'number' ? `${probe.dimension}d` : null;
          return {
            ...m,
            title: m.name,
            subtitle: `${m.model_kind} · ${m.provider} / ${m.model_id}`,
            description: m.base_url || '默认官方端点',
            status: m.is_active ? 'enabled' : 'disabled',
            tags: [m.model_kind, m.provider, ...(dimTag ? [dimTag] : []), ...(m.is_default ? ['默认模型'] : [])],
            meta: m.model_kind === 'chat' ? `用量 ${m.total_tokens_used} tok` : `健康: ${m.last_health_status}`,
          };
        }),
    [modelsQuery.data, kindFilter],
  );

  const { open, resource: inspectModel, select: setInspectModel } = useAiResourceSelection(catalogItems);

  if (open) return (
    <AiResourceDetail title={inspectModel ? `模型详情 · ${inspectModel.name}` : '模型详情'} loading={modelsQuery.isFetching} onBack={() => setInspectModel(null)}>
        {inspectModel ? (
          <Tabs
            items={[
              {
                key: 'basic',
                label: '基础信息与参数',
                children: (
                  <Descriptions bordered size="small" column={1}>
                    <Descriptions.Item label="模型名称">{inspectModel.name}</Descriptions.Item>
                    <Descriptions.Item label="提供商">{inspectModel.provider}</Descriptions.Item>
                    <Descriptions.Item label="Model ID">{inspectModel.model_id}</Descriptions.Item>
                    <Descriptions.Item label="Endpoint">{inspectModel.base_url || '-'}</Descriptions.Item>
                    <Descriptions.Item label="模型类型">{inspectModel.model_kind}</Descriptions.Item>
                    {inspectModel.model_kind === 'chat' ? (
                      <Descriptions.Item label="角色路由标签">
                        {inspectModel.routing_tags?.length
                          ? inspectModel.routing_tags.map((t) => <Tag key={t}>{CHAT_ROUTING_TAG_LABELS[t] ?? t}</Tag>)
                          : '未配置（仅按默认模型兜底）'}
                      </Descriptions.Item>
                    ) : null}
                    <Descriptions.Item label="API Key 脱敏">{inspectModel.masked_api_key || '******'}</Descriptions.Item>
                    <Descriptions.Item label="最近能力探针">
                      <Tag>{inspectModel.last_health_status}</Tag>
                      {inspectModel.last_tested_at ? ` · ${formatDateTime(inspectModel.last_tested_at)}` : ' · 未探测'}
                    </Descriptions.Item>
                    <Descriptions.Item label="用量与状态">
                      {inspectModel.total_tokens_used} tokens · <StatusTag value={inspectModel.is_active ? 'enabled' : 'disabled'} />
                    </Descriptions.Item>
                    <Descriptions.Item label="创建时间">{formatDateTime(inspectModel.created_at)}</Descriptions.Item>
                  </Descriptions>
                ),
              },
              {
                key: 'usage',
                label: '调用示例与权限',
                children: (
                  <pre style={{ background: 'var(--atp-subtle)', padding: 12, borderRadius: 6, fontSize: 12 }}>
                    {`# Pydantic AI Runtime 自动路由当前组织默认模型\nmodel_id: ${inspectModel.id}\nprovider: ${inspectModel.provider}\nmodel: ${inspectModel.model_id}\nscope: organization#${activeOrgId}`}
                  </pre>
                ),
              },
            ]}
          />
        ) : null}
    </AiResourceDetail>
  );

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="模型管理"
        subtitle="统一纳管组织级大语言模型提供商、加密凭据、默认路由策略与连通性诊断"
        extra={
          <Space>
            <Select
              size="small"
              style={{ width: 180 }}
              value={activeOrgId || undefined}
              onChange={setOrgId}
              options={organizations.map((o) => ({ value: o.id, label: o.name }))}
            />
            <Select
              size="small"
              style={{ width: 150 }}
              value={kindFilter}
              onChange={setKindFilter}
              options={[
                { value: 'all', label: '全部模型类型' },
                { value: 'chat', label: '对话 (chat)' },
                { value: 'embedding', label: '向量化 (embedding)' },
                { value: 'rerank', label: '重排 (rerank)' },
              ]}
            />
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新增模型
            </Button>
          </Space>
        }
      />

      <AiAssetCatalogView
        items={catalogItems}
        loading={modelsQuery.isFetching}
        error={modelsQuery.error}
        onRetry={modelsQuery.refetch}
        onInspect={setInspectModel}
        renderCardActions={(item) => (
          <Button
            size="small"
            type="link"
            icon={<ApiOutlined />}
            loading={testMutation.isPending}
            onClick={() => testMutation.mutate(item.id)}
          >
            测试
          </Button>
        )}
        columns={[
          { title: '模型名称', dataIndex: 'name' },
          { title: '类型', dataIndex: 'model_kind', width: 95, render: (v: string) => <Tag color={v === 'embedding' ? 'purple' : v === 'rerank' ? 'cyan' : 'blue'}>{v}</Tag> },
          { title: '提供商', dataIndex: 'provider', width: 110, render: (v: string) => <Tag>{v}</Tag> },
          { title: 'Model ID', dataIndex: 'model_id' },
          { title: '探针健康', dataIndex: 'last_health_status', width: 95, render: (v: string) => <Tag color={v === 'healthy' ? 'green' : v === 'unknown' ? 'default' : 'orange'}>{v}</Tag> },
          { title: '状态', dataIndex: 'status', width: 85, render: (v: string) => <StatusTag value={v} /> },
          { title: '默认', dataIndex: 'is_default', width: 70, render: (v: boolean) => (v ? <Tag color="blue">默认</Tag> : '-') },
          {
            title: '操作',
            width: 150,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" onClick={() => setInspectModel(r)}>
                  详情
                </Button>
                <Button size="small" type="link" onClick={() => testMutation.mutate(r.id)}>
                  探测
                </Button>
                <Button size="small" type="link" onClick={() => toggleMutation.mutate({ id: r.id, active: !r.is_active })}>
                  {r.is_active ? '停用' : '启用'}
                </Button>
              </Space>
            ),
          },
        ]}
      />

      <Modal title="新增模型配置" open={createOpen} onCancel={() => setCreateOpen(false)} onOk={() => form.submit()} confirmLoading={createMutation.isPending} destroyOnHidden>
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="name" label="配置名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：生产主模型 DeepSeek-V3 / BGE-M3" />
          </Form.Item>
          <Form.Item name="provider" label="提供商" initialValue="openai_compatible">
            <Select options={[
              { value: 'openai_compatible', label: 'OpenAI 兼容 (OpenAI/DeepSeek/vLLM)' },
              { value: 'tei', label: 'Hugging Face TEI (/embed, /rerank)' },
              { value: 'anthropic', label: 'Anthropic Claude' },
              { value: 'domestic', label: '国产大模型' },
              { value: 'test_double', label: '测试桩模型' },
            ]} />
          </Form.Item>
          <Form.Item name="model_kind" label="模型类型" initialValue="chat">
            <Select
              onChange={(kind) => { if (kind !== 'chat') form.setFieldValue('routing_tags', []); }}
              options={[
                { value: 'chat', label: '对话 / 推理 / 编码 / 复审 (chat)' },
                { value: 'embedding', label: '向量化 (embedding) — 在知识库配置中绑定' },
                { value: 'rerank', label: '重排 (rerank) — 在知识库配置中绑定' },
              ]}
            />
          </Form.Item>
          {selectedKind === 'chat' ? (
            <Form.Item name="routing_tags" label="角色路由标签" extra="仅对话类模型参与多角色自动路由；向量化与重排模型直接由模型类型与知识库绑定生效。">
              <Select mode="multiple" placeholder="选择该模型承担的 Agent 角色" options={[...CHAT_ROUTING_TAG_OPTIONS]} />
            </Form.Item>
          ) : null}
          <Form.Item name="model_id" label="模型标识 (Model ID)" rules={[{ required: true, message: '请输入模型 ID' }]}>
            <Input placeholder="例如：gpt-4o / BAAI/bge-m3 / BAAI/bge-reranker-v2-m3" />
          </Form.Item>
          <Form.Item name="base_url" label="API Base URL" initialValue="https://api.openai.com/v1"><Input /></Form.Item>
          <Form.Item name="api_key" label="API Key（后端加密存储，不回显明文）" rules={[{ required: true, message: '请输入 API Key' }]}><Input.Password /></Form.Item>
          <Space size={16}>
            <Form.Item name="timeout_seconds" label="超时 (秒)" initialValue={60}><InputNumber min={5} max={300} /></Form.Item>
            <Form.Item name="is_default" label="设为组织默认" valuePropName="checked"><Switch /></Form.Item>
          </Space>
        </Form>
      </Modal>

    </div>
  );
}
