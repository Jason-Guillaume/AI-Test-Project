/**
 * 系统管理后台 - 模型管理页面：支持新增/安全编辑、只写密钥轮换、分项能力探针与引用检查安全删除/归档。
 */
import { ApiOutlined, DeleteOutlined, EditOutlined, KeyOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Select, Space, Switch, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import {
  adminAiApi,
  CHAT_ROUTING_TAG_LABELS,
  type ModelConfigCreatePayload,
  type ModelConfigUpdatePayload,
} from '../api/adminAiApi';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { ModelDeleteModal } from '../components/ModelDeleteModal';
import { ModelEditorModal } from '../components/ModelEditorModal';
import { ModelKeyRotateModal } from '../components/ModelKeyRotateModal';
import { ModelProbeModal } from '../components/ModelProbeModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ModelConfigOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface ModelCatalogRow extends AiCatalogItem {
  model: ModelConfigOut;
}

export function ModelsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { organizations, orgId, setOrgId } = useWorkspace();
  const activeOrgId = orgId ?? organizations[0]?.id ?? 0;

  const [kindFilter, setKindFilter] = useState<string>('all');
  const [editorOpen, setEditorOpen] = useState(false);
  const [editingModel, setEditingModel] = useState<ModelConfigOut | null>(null);
  const [rotateTarget, setRotateTarget] = useState<ModelConfigOut | null>(null);
  const [probeTarget, setProbeTarget] = useState<ModelConfigOut | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ModelConfigOut | null>(null);

  const modelsQuery = useQuery({
    queryKey: queryKeys.admin.models(activeOrgId),
    queryFn: () => adminAiApi.listModels(activeOrgId),
    enabled: Boolean(activeOrgId),
  });

  const refreshModels = () => void queryClient.invalidateQueries({ queryKey: queryKeys.admin.models(activeOrgId) });

  const createMutation = useMutation({
    mutationFn: (payload: ModelConfigCreatePayload) => adminAiApi.createModel(activeOrgId, payload),
    onSuccess: () => {
      message.success('模型配置已保存（API Key 已加密落库）');
      setEditorOpen(false);
      setEditingModel(null);
      refreshModels();
    },
    onError: (e) => message.error(getErrorMessage(e, '创建模型失败')),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: ModelConfigUpdatePayload }) =>
      adminAiApi.updateModel(activeOrgId, id, payload),
    onSuccess: () => {
      message.success('模型配置已更新');
      setEditorOpen(false);
      setEditingModel(null);
      refreshModels();
    },
    onError: (e) => message.error(getErrorMessage(e, '更新模型失败')),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, active }: { id: number; active: boolean }) => adminAiApi.toggleModel(activeOrgId, id, active),
    onSuccess: () => {
      message.success('模型启用状态已更新');
      refreshModels();
    },
    onError: (e) => message.error(getErrorMessage(e, '切换模型状态失败')),
  });

  const catalogItems = useMemo<ModelCatalogRow[]>(
    () =>
      (modelsQuery.data ?? [])
        .filter((m) => kindFilter === 'all' || m.model_kind === kindFilter)
        .map((m) => {
          const probe = (m.capability_probe_json ?? {}) as Record<string, unknown>;
          const dimTag = typeof probe.dimension === 'number' ? `${probe.dimension}d` : null;
          return {
            id: m.id,
            title: m.name,
            subtitle: `${m.model_kind} · ${m.provider} / ${m.model_id}`,
            description: m.base_url || '默认官方端点',
            status: m.is_active ? 'enabled' : 'disabled',
            tags: [m.model_kind, m.provider, ...(dimTag ? [dimTag] : []), ...(m.is_default ? ['默认模型'] : [])],
            meta: `密钥: ${m.has_api_key ? m.api_key_masked || '已配置' : '未配置'} · ${m.last_health_status}`,
            model: m,
          };
        }),
    [modelsQuery.data, kindFilter],
  );

  const { open, resource: inspectRow, select: setInspectRow } = useAiResourceSelection(catalogItems);
  const inspectModel = inspectRow?.model;

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectModel ? `模型详情 · ${inspectModel.name}` : '模型详情'}
          loading={modelsQuery.isFetching}
          onBack={() => setInspectRow(null)}
        >
          {inspectModel ? (
            <Space direction="vertical" className="atp-full-width" size={12}>
              <Space wrap>
                <Button size="small" type="primary" icon={<EditOutlined />} onClick={() => { setEditingModel(inspectModel); setEditorOpen(true); }}>
                  编辑配置
                </Button>
                <Button size="small" icon={<KeyOutlined />} onClick={() => setRotateTarget(inspectModel)}>
                  轮换密钥
                </Button>
                <Button size="small" icon={<ApiOutlined />} onClick={() => setProbeTarget(inspectModel)}>
                  分项能力探针
                </Button>
                <Button size="small" danger icon={<DeleteOutlined />} onClick={() => setDeleteTarget(inspectModel)}>
                  安全删除/归档
                </Button>
              </Space>
              <Tabs
                items={[
                  {
                    key: 'basic',
                    label: '基础信息与密钥状态',
                    children: (
                      <Descriptions bordered size="small" column={1}>
                        <Descriptions.Item label="模型名称">{inspectModel.name}</Descriptions.Item>
                        <Descriptions.Item label="提供商 / 协议">{inspectModel.provider}</Descriptions.Item>
                        <Descriptions.Item label="Model ID">{inspectModel.model_id}</Descriptions.Item>
                        <Descriptions.Item label="Base URL">{inspectModel.base_url || '-'}</Descriptions.Item>
                        <Descriptions.Item label="模型类型">{inspectModel.model_kind}</Descriptions.Item>
                        {inspectModel.model_kind === 'chat' ? (
                          <Descriptions.Item label="角色路由标签">
                            {inspectModel.routing_tags?.length
                              ? inspectModel.routing_tags.map((t) => <Tag key={t}>{CHAT_ROUTING_TAG_LABELS[t] ?? t}</Tag>)
                              : '未配置（仅按默认模型兜底）'}
                          </Descriptions.Item>
                        ) : null}
                        <Descriptions.Item label="凭据密钥状态">
                          <Space>
                            <Tag color={inspectModel.has_api_key ? 'green' : 'warning'}>
                              {inspectModel.has_api_key ? '已加密配置' : '未配置'}
                            </Tag>
                            <span>{inspectModel.api_key_masked || inspectModel.masked_api_key || '未配置'}</span>
                          </Space>
                        </Descriptions.Item>
                        <Descriptions.Item label="最近能力探针">
                          <Tag>{inspectModel.last_health_status}</Tag>
                          {inspectModel.last_tested_at ? ` · ${formatDateTime(inspectModel.last_tested_at)}` : ' · 未探测'}
                        </Descriptions.Item>
                        <Descriptions.Item label="启用状态">
                          <StatusTag value={inspectModel.is_active ? 'enabled' : 'disabled'} />
                        </Descriptions.Item>
                        <Descriptions.Item label="创建时间">{formatDateTime(inspectModel.created_at)}</Descriptions.Item>
                      </Descriptions>
                    ),
                  },
                  {
                    key: 'usage',
                    label: '路由绑定说明',
                    children: (
                      <pre style={{ background: 'var(--atp-subtle)', padding: 12, borderRadius: 6, fontSize: 12 }}>
                        {`# Pydantic AI Runtime 自动路由当前组织模型\nmodel_id: ${inspectModel.id}\nprovider: ${inspectModel.provider}\nmodel: ${inspectModel.model_id}\nscope: organization#${activeOrgId}`}
                      </pre>
                    ),
                  },
                ]}
              />
            </Space>
          ) : null}
        </AiResourceDetail>
      ) : (
        <div className="atp-page-shell">
          <PageHeader
            title="模型管理"
            subtitle="统一纳管组织级大语言模型、加密凭据轮换、分项能力探针与引用安全归档"
            extra={
              <Space>
                <Select size="small" style={{ width: 180 }} value={activeOrgId || undefined} onChange={setOrgId} options={organizations.map((o) => ({ value: o.id, label: o.name }))} />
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
                <Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingModel(null); setEditorOpen(true); }}>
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
            onInspect={setInspectRow}
            renderCardActions={(row) => (
              <Space size={2}>
                <Button size="small" type="link" icon={<ApiOutlined />} onClick={() => setProbeTarget(row.model)}>探测</Button>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingModel(row.model); setEditorOpen(true); }}>编辑</Button>
              </Space>
            )}
            columns={[
              { title: '模型名称', dataIndex: 'title' },
              { title: '类型', width: 95, render: (_, r) => <Tag color={r.model.model_kind === 'embedding' ? 'purple' : r.model.model_kind === 'rerank' ? 'cyan' : 'blue'}>{r.model.model_kind}</Tag> },
              { title: '提供商', width: 115, render: (_, r) => <Tag>{r.model.provider}</Tag> },
              { title: 'Model ID', render: (_, r) => r.model.model_id },
              {
                title: '密钥状态',
                width: 150,
                render: (_, r) => (
                  <Tag color={r.model.has_api_key ? 'green' : 'warning'}>
                    {r.model.has_api_key ? (r.model.api_key_masked || r.model.masked_api_key) : '未配置'}
                  </Tag>
                ),
              },
              { title: '探针健康', width: 95, render: (_, r) => <Tag color={r.model.last_health_status === 'healthy' ? 'green' : r.model.last_health_status === 'unknown' ? 'default' : 'orange'}>{r.model.last_health_status}</Tag> },
              {
                title: '启用',
                width: 75,
                render: (_, r) => <Switch size="small" checked={r.model.is_active} loading={toggleMutation.isPending} onChange={(active) => toggleMutation.mutate({ id: r.model.id, active })} />,
              },
              {
                title: '操作',
                width: 260,
                render: (_, r) => (
                  <Space size={2} wrap>
                    <Button size="small" type="link" onClick={() => setInspectRow(r)}>详情</Button>
                    <Button size="small" type="link" onClick={() => { setEditingModel(r.model); setEditorOpen(true); }}>编辑</Button>
                    <Button size="small" type="link" onClick={() => setRotateTarget(r.model)}>轮换密钥</Button>
                    <Button size="small" type="link" onClick={() => setProbeTarget(r.model)}>探测</Button>
                    <Button size="small" type="link" danger onClick={() => setDeleteTarget(r.model)}>删除</Button>
                  </Space>
                ),
              },
            ]}
          />
        </div>
      )}

      <ModelEditorModal
        open={editorOpen}
        editingModel={editingModel}
        models={modelsQuery.data ?? []}
        loading={createMutation.isPending || updateMutation.isPending}
        onCancel={() => { setEditorOpen(false); setEditingModel(null); }}
        onCreate={(payload) => createMutation.mutate(payload)}
        onUpdate={(id, payload) => updateMutation.mutate({ id, payload })}
      />
      <ModelKeyRotateModal orgId={activeOrgId} model={rotateTarget} onClose={() => setRotateTarget(null)} onSuccess={refreshModels} />
      <ModelProbeModal orgId={activeOrgId} model={probeTarget} onClose={() => setProbeTarget(null)} onProbed={refreshModels} />
      <ModelDeleteModal orgId={activeOrgId} model={deleteTarget} models={modelsQuery.data ?? []} onClose={() => setDeleteTarget(null)} onSuccess={refreshModels} />
    </>
  );
}
