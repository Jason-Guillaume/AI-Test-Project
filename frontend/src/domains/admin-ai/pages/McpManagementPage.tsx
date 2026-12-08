/**
 * 系统管理后台 - MCP 管理页面：支持注册/编辑、引用检查安全删除、工具发现 Diff 反馈、逐工具策略治理与受控调试。
 */
import { ApiOutlined, DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Select, Space, Switch, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, type McpDiscoverResponse, type McpToolPolicy } from '../api/adminAiApi';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { McpDeleteModal } from '../components/McpDeleteModal';
import { McpServerDetailView } from '../components/McpServerDetailView';
import { McpServerEditorModal } from '../components/McpServerEditorModal';
import { McpToolDebugModal, type McpToolInspectItem } from '../components/McpToolDebugModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { McpServerOut, Schemas } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface McpCatalogRow extends AiCatalogItem {
  server: McpServerOut;
}

export function McpManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const [editorOpen, setEditorOpen] = useState(false);
  const [editingServer, setEditingServer] = useState<McpServerOut | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<McpServerOut | null>(null);
  const [discoverBanner, setDiscoverBanner] = useState<{ serverId: number; serverName: string; res: McpDiscoverResponse } | null>(null);
  const [debugContext, setDebugContext] = useState<{ server: McpServerOut; tool: McpToolInspectItem } | null>(null);

  const mcpQuery = useQuery({
    queryKey: queryKeys.admin.mcpServers(activePid),
    queryFn: () => adminAiApi.listMcpServers(activePid),
    enabled: Boolean(activePid),
  });

  const refreshMcp = () => void queryClient.invalidateQueries({ queryKey: queryKeys.admin.mcpServers(activePid) });

  const createMutation = useMutation({
    mutationFn: (payload: Schemas['McpServerCreate']) => adminAiApi.createMcpServer(activePid, payload),
    onSuccess: () => {
      message.success('MCP Server 已注册');
      setEditorOpen(false);
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, '注册 MCP Server 失败')),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: Schemas['McpServerUpdate'] }) =>
      adminAiApi.updateMcpServer(activePid, id, payload),
    onSuccess: () => {
      message.success('MCP Server 配置已更新');
      setEditorOpen(false);
      setEditingServer(null);
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, '更新 MCP Server 失败')),
  });

  const discoverMutation = useMutation({
    mutationFn: async (srv: McpServerOut) => ({ srv, res: await adminAiApi.discoverMcp(activePid, srv.id) }),
    onSuccess: ({ srv, res }) => {
      setDiscoverBanner({ serverId: srv.id, serverName: srv.name, res });
      if (res.ok) message.success(`「${srv.name}」工具发现完成`);
      else message.error(res.detail || 'MCP 工具发现失败');
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, 'MCP 发现失败')),
  });

  const toggleServerMutation = useMutation({
    mutationFn: ({ serverId, enabled }: { serverId: number; enabled: boolean }) =>
      adminAiApi.updateMcpServer(activePid, serverId, { enabled }),
    onSuccess: () => {
      message.success('MCP Server 启停状态已更新');
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, '更新 MCP Server 状态失败')),
  });

  const toggleToolMutation = useMutation({
    mutationFn: async ({ server, toolName, enabled }: { server: McpServerOut; toolName: string; enabled: boolean }) => {
      const updated = await adminAiApi.toggleMcpTool(activePid, server.id, toolName, enabled);
      const prevPol = (server.tool_policies_json ?? {})[toolName] as McpToolPolicy | undefined;
      if (prevPol && prevPol.enabled !== enabled) {
        return adminAiApi.updateMcpServer(activePid, server.id, {
          tool_policies_json: { ...(server.tool_policies_json ?? {}), [toolName]: { ...prevPol, enabled } },
        });
      }
      return updated;
    },
    onSuccess: (_, vars) => {
      message.success(`工具 ${vars.toolName} 已${vars.enabled ? '启用' : '停用'}`);
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, '切换 MCP 工具状态失败')),
  });

  const policyMutation = useMutation({
    mutationFn: ({ server, toolName, policy }: { server: McpServerOut; toolName: string; policy: McpToolPolicy }) =>
      adminAiApi.updateMcpServer(activePid, server.id, {
        tool_policies_json: { ...(server.tool_policies_json ?? {}), [toolName]: policy },
      }),
    onSuccess: () => {
      message.success('工具安全策略已更新');
      refreshMcp();
    },
    onError: (e) => message.error(getErrorMessage(e, '更新工具策略失败')),
  });

  const catalogItems = useMemo<McpCatalogRow[]>(
    () =>
      (mcpQuery.data ?? []).map((s) => ({
        id: s.id,
        title: s.name,
        subtitle: `${s.transport} · ${s.endpoint_url || s.command}`,
        description: `已发现 ${s.discovered_tools.length} 个远程工具（禁用 ${(s.disabled_tools ?? []).length} 个）`,
        status: s.enabled ? 'enabled' : 'disabled',
        tags: [s.transport, `工具 ${s.discovered_tools.length}`, s.required_role],
        meta: formatDateTime(s.last_connected_at, '未连接'),
        server: s,
      })),
    [mcpQuery.data],
  );

  const { open, resource: inspectRow, select: setInspectRow } = useAiResourceSelection(catalogItems);
  const inspectServer = inspectRow?.server;

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectServer ? `MCP 详情 · ${inspectServer.name}` : 'MCP 详情'}
          loading={mcpQuery.isFetching}
          onBack={() => setInspectRow(null)}
        >
          {inspectServer ? (
            <McpServerDetailView
              server={inspectServer}
              discoverResult={discoverBanner?.serverId === inspectServer.id ? discoverBanner.res : null}
              discoverLoading={discoverMutation.isPending}
              serverToggleLoading={toggleServerMutation.isPending}
              toolToggleLoading={toggleToolMutation.isPending}
              policySaving={policyMutation.isPending}
              onDiscover={() => discoverMutation.mutate(inspectServer)}
              onEdit={() => { setEditingServer(inspectServer); setEditorOpen(true); }}
              onDelete={() => setDeleteTarget(inspectServer)}
              onToggleServer={(enabled) => toggleServerMutation.mutate({ serverId: inspectServer.id, enabled })}
              onToggleTool={(toolName, enabled) => toggleToolMutation.mutate({ server: inspectServer, toolName, enabled })}
              onUpdateToolPolicy={(toolName, policy) => policyMutation.mutate({ server: inspectServer, toolName, policy })}
              onDebugTool={(tool) => setDebugContext({ server: inspectServer, tool })}
            />
          ) : null}
        </AiResourceDetail>
      ) : (
        <div className="atp-page-shell">
          <PageHeader
            title="MCP 管理"
            subtitle="管理受控 MCP 服务端接入、认证凭据、工具发现 Diff、逐工具策略与安全调试"
            extra={
              <Space>
                <Select size="small" style={{ width: 220 }} value={activePid || undefined} onChange={setProjectId} options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))} />
                <Button type="primary" icon={<PlusOutlined />} onClick={() => { setEditingServer(null); setEditorOpen(true); }}>
                  注册 MCP Server
                </Button>
              </Space>
            }
          />

          {discoverBanner ? (
            <Alert
              style={{ marginBottom: 12 }}
              closable
              onClose={() => setDiscoverBanner(null)}
              type={discoverBanner.res.ok ? 'success' : 'error'}
              showIcon
              message={
                discoverBanner.res.ok
                  ? `「${discoverBanner.serverName}」工具发现 Diff：新增 ${(discoverBanner.res.diff?.added_tools ?? discoverBanner.res.added_tools ?? []).length}、移除 ${(discoverBanner.res.diff?.removed_tools ?? discoverBanner.res.removed_tools ?? []).length}、未变 ${(discoverBanner.res.diff?.unchanged_tools ?? discoverBanner.res.unchanged_tools ?? []).length}`
                  : `「${discoverBanner.serverName}」工具发现失败：${discoverBanner.res.detail || ''}`
              }
            />
          ) : null}

          <AiAssetCatalogView
            items={catalogItems}
            loading={mcpQuery.isFetching}
            error={mcpQuery.error}
            onRetry={mcpQuery.refetch}
            onInspect={setInspectRow}
            renderCardActions={(row) => (
              <Space size={2}>
                <Button size="small" type="link" icon={<ApiOutlined />} loading={discoverMutation.isPending} onClick={() => discoverMutation.mutate(row.server)}>发现</Button>
                <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingServer(row.server); setEditorOpen(true); }}>编辑</Button>
              </Space>
            )}
            columns={[
              { title: '服务名称', dataIndex: 'title' },
              { title: '协议', width: 120, render: (_, r) => <Tag>{r.server.transport}</Tag> },
              { title: 'Endpoint / 命令', ellipsis: true, render: (_, r) => r.server.endpoint_url || r.server.command || '-' },
              { title: '已发现工具', width: 95, render: (_, r) => r.server.discovered_tools.length },
              {
                title: '启用',
                width: 75,
                render: (_, r) => <Switch size="small" checked={r.server.enabled} loading={toggleServerMutation.isPending} onChange={(enabled) => toggleServerMutation.mutate({ serverId: r.server.id, enabled })} />,
              },
              {
                title: '操作',
                width: 240,
                render: (_, r) => (
                  <Space size={2} wrap>
                    <Button size="small" type="link" onClick={() => setInspectRow(r)}>详情</Button>
                    <Button size="small" type="link" icon={<EditOutlined />} onClick={() => { setEditingServer(r.server); setEditorOpen(true); }}>编辑</Button>
                    <Button size="small" type="link" loading={discoverMutation.isPending} onClick={() => discoverMutation.mutate(r.server)}>发现工具</Button>
                    <Button size="small" type="link" danger icon={<DeleteOutlined />} onClick={() => setDeleteTarget(r.server)}>删除</Button>
                  </Space>
                ),
              },
            ]}
          />
        </div>
      )}

      <McpServerEditorModal
        open={editorOpen}
        projectId={activePid}
        editingServer={editingServer}
        loading={createMutation.isPending || updateMutation.isPending}
        onCancel={() => { setEditorOpen(false); setEditingServer(null); }}
        onCreate={(payload) => createMutation.mutate(payload)}
        onUpdate={(id, payload) => updateMutation.mutate({ id, payload })}
      />
      <McpDeleteModal projectId={activePid} server={deleteTarget} onClose={() => setDeleteTarget(null)} onDeleted={refreshMcp} />
      <McpToolDebugModal
        projectId={activePid}
        serverId={debugContext?.server.id ?? 0}
        tool={debugContext?.tool ?? null}
        policy={debugContext ? ((debugContext.server.tool_policies_json ?? {})[debugContext.tool.name] as McpToolPolicy | undefined) : undefined}
        onClose={() => setDebugContext(null)}
      />
    </>
  );
}
