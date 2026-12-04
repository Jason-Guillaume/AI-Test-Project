/**
 * 系统管理后台 - Agent 角色模板全生命周期治理页：
 * 支持新建/编辑、复制、启停、不可变版本发布与回滚、受控删除与在线沙箱调试。
 */
import {
  BugOutlined,
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  HistoryOutlined,
  PlusOutlined,
} from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Popconfirm, Select, Space, Switch, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, type AgentConfigPayload } from '../api/adminAiApi';
import { AgentDebugModal } from '../components/AgentDebugModal';
import { AgentEditorModal } from '../components/AgentEditorModal';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { ConfigRevisionsDrawer } from '../components/ConfigRevisionsDrawer';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AgentConfigOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type AgentRow = AgentConfigOut & AiCatalogItem;

export function AgentsManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingAgent, setEditingAgent] = useState<AgentConfigOut | null>(null);
  const [revisionAgent, setRevisionAgent] = useState<AgentConfigOut | null>(null);
  const [debugAgent, setDebugAgent] = useState<AgentConfigOut | null>(null);

  const agentsQuery = useQuery({
    queryKey: queryKeys.admin.agents(activePid),
    queryFn: () => adminAiApi.listAgents(activePid),
    enabled: Boolean(activePid),
  });
  const toolsQuery = useQuery({
    queryKey: queryKeys.admin.tools(activePid),
    queryFn: () => adminAiApi.listTools(activePid),
    enabled: Boolean(activePid),
  });
  const skillsQuery = useQuery({
    queryKey: queryKeys.admin.skills(activePid),
    queryFn: () => adminAiApi.listSkills(activePid),
    enabled: Boolean(activePid),
  });

  const refreshAgents = () => void queryClient.invalidateQueries({ queryKey: queryKeys.admin.agents(activePid) });

  const saveMutation = useMutation({
    mutationFn: (payload: AgentConfigPayload & { slug: string }) =>
      editingAgent ? adminAiApi.updateAgent(activePid, editingAgent.id, payload) : adminAiApi.createAgent(activePid, payload),
    onSuccess: () => {
      message.success(editingAgent ? 'Agent 模板已更新' : 'Agent 模板已创建');
      setEditorOpen(false);
      setEditingAgent(null);
      refreshAgents();
    },
    onError: (err) => message.error(getErrorMessage(err, '保存 Agent 失败')),
  });

  const copyMutation = useMutation({
    mutationFn: (id: number) => adminAiApi.copyAgent(activePid, id),
    onSuccess: (created) => {
      message.success(`已复制 Agent：${created.name}`);
      refreshAgents();
    },
    onError: (err) => message.error(getErrorMessage(err, '复制 Agent 失败')),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ id, enabled }: { id: number; enabled: boolean }) => adminAiApi.updateAgent(activePid, id, { enabled }),
    onSuccess: () => {
      message.success('Agent 启停状态已更新');
      refreshAgents();
    },
    onError: (err) => message.error(getErrorMessage(err, '状态切换失败')),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => adminAiApi.deleteAgent(activePid, id),
    onSuccess: () => {
      message.success('Agent 已受控删除');
      refreshAgents();
    },
    onError: (err) => message.error(getErrorMessage(err, '删除 Agent 失败')),
  });

  const catalogItems = useMemo<AgentRow[]>(
    () =>
      (agentsQuery.data ?? []).map((a) => ({
        ...a,
        title: a.name,
        subtitle: `${a.role_type ?? 'worker'} · ${a.slug}`,
        description: a.description,
        status: a.enabled ? 'enabled' : 'disabled',
        tags: [`工具 ${a.allowed_tools.length}`, ...(a.require_approval_for_side_effects ? ['审批拦截'] : [])],
        meta: `调用上限 ${a.max_model_calls}/${a.max_tool_calls}`,
      })),
    [agentsQuery.data],
  );

  const { open, resource: inspectAgent, select: setInspectAgent } = useAiResourceSelection(catalogItems);

  const renderActions = (row: AgentConfigOut) => (
    <Space size={2} wrap>
      <Button size="small" type="link" icon={<BugOutlined />} onClick={() => setDebugAgent(row)}>调试</Button>
      <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingAgent(row); setEditorOpen(true); }}>编辑</Button>
      <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => copyMutation.mutate(row.id)}>复制</Button>
      <Button size="small" type="link" icon={<HistoryOutlined />} onClick={() => setRevisionAgent(row)}>版本</Button>
      <Popconfirm title={`确认删除 Agent「${row.name}」？`} onConfirm={() => deleteMutation.mutate(row.id)}>
        <Button size="small" type="link" danger icon={<DeleteOutlined />}>删除</Button>
      </Popconfirm>
    </Space>
  );

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectAgent ? `Agent 详情 · ${inspectAgent.name}` : 'Agent 详情'}
          loading={agentsQuery.isFetching}
          onBack={() => setInspectAgent(null)}
        >
          {inspectAgent ? (
            <Space direction="vertical" className="atp-full-width" size={12}>
              <Space wrap>{renderActions(inspectAgent)}</Space>
              <Tabs
                items={[
                  {
                    key: 'overview',
                    label: '基础信息与治理策略',
                    children: (
                      <Descriptions bordered size="small" column={2}>
                        <Descriptions.Item label="名称">{inspectAgent.name}</Descriptions.Item>
                        <Descriptions.Item label="角色 / Slug">{inspectAgent.role_type} · {inspectAgent.slug}</Descriptions.Item>
                        <Descriptions.Item label="最大模型/工具调用">{inspectAgent.max_model_calls} / {inspectAgent.max_tool_calls}</Descriptions.Item>
                        <Descriptions.Item label="超时上限">{inspectAgent.timeout_seconds}s</Descriptions.Item>
                        <Descriptions.Item label="副作用审批" span={2}>
                          {inspectAgent.require_approval_for_side_effects ? <Tag color="warning">强制人工审批</Tag> : <Tag>自动放行</Tag>}
                        </Descriptions.Item>
                        <Descriptions.Item label="System Prompt" span={2}>
                          <pre style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 12 }}>{inspectAgent.system_prompt || '（未配置）'}</pre>
                        </Descriptions.Item>
                      </Descriptions>
                    ),
                  },
                  {
                    key: 'permissions',
                    label: '工具与技能授权',
                    children: (
                      <Space direction="vertical" className="atp-full-width" size={10}>
                        <div>
                          <div style={{ fontWeight: 600, marginBottom: 6 }}>授权工具白名单：</div>
                          <Space wrap>{inspectAgent.allowed_tools.length ? inspectAgent.allowed_tools.map((t) => <Tag key={t} color="blue">{t}</Tag>) : <Tag>按默认策略</Tag>}</Space>
                        </div>
                        <div>
                          <div style={{ fontWeight: 600, marginBottom: 6 }}>授权技能列表：</div>
                          <Space wrap>{inspectAgent.allowed_skills.length ? inspectAgent.allowed_skills.map((s) => <Tag key={s} color="purple">{s}</Tag>) : <Tag>按会话动态加载</Tag>}</Space>
                        </div>
                      </Space>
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
            title="Agent 管理"
            subtitle="全生命周期治理 Pydantic AI 角色模板、工具白名单、不可变版本与在线沙箱调试"
            extra={
              <Space>
                <Select
                  size="small"
                  style={{ width: 220 }}
                  value={activePid || undefined}
                  onChange={setProjectId}
                  options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
                />
                <Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingAgent(null); setEditorOpen(true); }}>
                  新建 Agent
                </Button>
              </Space>
            }
          />
          <AiAssetCatalogView
            items={catalogItems}
            loading={agentsQuery.isFetching}
            error={agentsQuery.error}
            onRetry={agentsQuery.refetch}
            onInspect={setInspectAgent}
            renderCardActions={(item) => (
              <Button size="small" type="link" icon={<BugOutlined />} onClick={() => setDebugAgent(item)}>调试</Button>
            )}
            columns={[
              { title: 'Agent 名称', dataIndex: 'name' },
              { title: '角色 / Slug', width: 170, render: (_, r) => <Space size={4}><Tag color="cyan">{r.role_type}</Tag><Tag>{r.slug}</Tag></Space> },
              { title: '最大调用', width: 105, render: (_, r) => `${r.max_model_calls}/${r.max_tool_calls}` },
              {
                title: '启用',
                width: 75,
                render: (_, r) => (
                  <Switch
                    size="small"
                    checked={r.enabled}
                    loading={toggleMutation.isPending}
                    onChange={(enabled) => toggleMutation.mutate({ id: r.id, enabled })}
                  />
                ),
              },
              { title: '状态', dataIndex: 'status', width: 85, render: (v: string) => <StatusTag value={v} /> },
              { title: '操作', width: 320, render: (_, r) => renderActions(r) },
            ]}
          />
        </div>
      )}

      <AgentEditorModal
        open={editorOpen}
        editingAgent={editingAgent}
        tools={toolsQuery.data ?? []}
        skills={skillsQuery.data ?? []}
        loading={saveMutation.isPending}
        onCancel={() => { setEditorOpen(false); setEditingAgent(null); }}
        onSubmit={(payload) => saveMutation.mutate(payload)}
      />
      <AgentDebugModal projectId={activePid} agent={debugAgent} skills={skillsQuery.data ?? []} onClose={() => setDebugAgent(null)} />
      <ConfigRevisionsDrawer
        open={Boolean(revisionAgent)}
        title={`Agent 版本管理 · ${revisionAgent?.name ?? ''}`}
        queryKey={['project', activePid, 'agent-revisions', revisionAgent?.id]}
        fetchRevisions={() => adminAiApi.listAgentRevisions(activePid, revisionAgent!.id)}
        onPublish={(note) => adminAiApi.publishAgentRevision(activePid, revisionAgent!.id, note)}
        onRollback={(ver) => adminAiApi.rollbackAgent(activePid, revisionAgent!.id, ver)}
        onSuccessRefresh={refreshAgents}
        onClose={() => setRevisionAgent(null)}
      />
    </>
  );
}
