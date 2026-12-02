/**
 * 系统管理后台 - MCP 管理页面（ARTEX 风格卡片/列表双视图 + MCP 注册、工具发现与详情抽屉）。
 */
import { ApiOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Form, Input, Modal, Select, Space, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi } from '@/domains/admin-ai/api/adminAiApi';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { AiAssetCatalogView, type AiCatalogItem } from '@/domains/admin-ai/components/AiAssetCatalogView';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { McpServerOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type McpRow = McpServerOut & AiCatalogItem;

export function McpManagementPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const [createOpen, setCreateOpen] = useState(false);
  const [form] = Form.useForm();

  const mcpQuery = useQuery({
    queryKey: queryKeys.admin.mcpServers(activePid),
    queryFn: () => adminAiApi.listMcpServers(activePid),
    enabled: Boolean(activePid),
  });

  const createMutation = useMutation({
    mutationFn: (v: { name: string; transport: 'stdio' | 'streamable_http' | 'sse'; endpoint_url?: string; command?: string }) =>
      adminAiApi.createMcpServer(activePid, {
        name: v.name,
        transport: v.transport,
        endpoint_url: v.endpoint_url ?? '',
        command: v.command ?? '',
        required_role: 'tester',
        allow_command_execution: false,
        timeout_seconds: 30,
        enabled: true,
      }),
    onSuccess: () => {
      message.success('MCP Server 已注册');
      setCreateOpen(false);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.mcpServers(activePid) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const discoverMutation = useMutation({
    mutationFn: (serverId: number) => adminAiApi.discoverMcp(activePid, serverId),
    onSuccess: () => {
      message.success('MCP 工具发现完成');
      void queryClient.invalidateQueries({ queryKey: queryKeys.admin.mcpServers(activePid) });
    },
    onError: (e) => message.error(getErrorMessage(e, 'MCP 发现失败')),
  });

  const catalogItems = useMemo<McpRow[]>(
    () =>
      (mcpQuery.data ?? []).map((s) => ({
        ...s,
        title: s.name,
        subtitle: `${s.transport} · ${s.endpoint_url}`,
        description: `已发现 ${s.discovered_tools.length} 个远程工具`,
        status: s.enabled ? 'enabled' : 'disabled',
        tags: [s.transport, `工具 ${s.discovered_tools.length}`],
        meta: formatDateTime(s.last_connected_at, '未连接'),
      })),
    [mcpQuery.data],
  );

  const { open, resource: inspectServer, select: setInspectServer } = useAiResourceSelection(catalogItems);

  if (open) return (
    <AiResourceDetail title={inspectServer ? `MCP 详情 · ${inspectServer.name}` : 'MCP 详情'} loading={mcpQuery.isFetching} onBack={() => setInspectServer(null)}>
        {inspectServer ? (
          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="服务名称">{inspectServer.name}</Descriptions.Item>
            <Descriptions.Item label="传输协议">{inspectServer.transport}</Descriptions.Item>
            <Descriptions.Item label="Endpoint">{inspectServer.endpoint_url}</Descriptions.Item>
            <Descriptions.Item label="状态">
              <StatusTag value={inspectServer.enabled ? 'enabled' : 'disabled'} />
            </Descriptions.Item>
            <Descriptions.Item label="已发现工具">
              <Space wrap>
                {inspectServer.discovered_tools.length > 0
                  ? inspectServer.discovered_tools.map((t, idx) => (
                      <Tag key={idx} color="blue">
                        {String((t as { name?: string }).name ?? `tool-${idx + 1}`)}
                      </Tag>
                    ))
                  : '尚未执行工具发现'}
              </Space>
            </Descriptions.Item>
          </Descriptions>
        ) : null}
    </AiResourceDetail>
  );

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="MCP 管理"
        subtitle="管理受控 Model Context Protocol 服务端接入、传输协议配置、远程工具发现与健康状态"
        extra={
          <Space>
            <Select
              size="small"
              style={{ width: 220 }}
              value={activePid || undefined}
              onChange={setProjectId}
              options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
            />
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              注册 MCP Server
            </Button>
          </Space>
        }
      />

      <AiAssetCatalogView
        items={catalogItems}
        loading={mcpQuery.isFetching}
        error={mcpQuery.error}
        onRetry={mcpQuery.refetch}
        onInspect={setInspectServer}
        renderCardActions={(item) => (
          <Button
            size="small"
            type="link"
            icon={<ApiOutlined />}
            loading={discoverMutation.isPending}
            onClick={() => discoverMutation.mutate(item.id)}
          >
            发现工具
          </Button>
        )}
        columns={[
          { title: '服务名称', dataIndex: 'name' },
          { title: '协议', dataIndex: 'transport', width: 110, render: (v: string) => <Tag>{v}</Tag> },
          { title: 'Endpoint', dataIndex: 'endpoint_url', ellipsis: true },
          { title: '已发现工具数', width: 110, render: (_, r) => r.discovered_tools.length },
          { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '操作',
            width: 150,
            render: (_, r) => (
              <Space size={4}>
                <Button size="small" type="link" onClick={() => setInspectServer(r)}>
                  详情
                </Button>
                <Button size="small" type="link" onClick={() => discoverMutation.mutate(r.id)}>
                  发现工具
                </Button>
              </Space>
            ),
          },
        ]}
      />

      <Modal
        title="注册 MCP Server"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={createMutation.isPending}
        destroyOnClose
      >
        <Form form={form} layout="vertical" onFinish={(v) => createMutation.mutate(v)}>
          <Form.Item name="name" label="服务名称" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="例如：internal-test-mcp" />
          </Form.Item>
          <Form.Item name="transport" label="传输协议" initialValue="streamable_http">
            <Select
              options={[
                { value: 'streamable_http', label: 'Streamable HTTP' },
                { value: 'sse', label: 'SSE' },
                { value: 'stdio', label: 'Stdio (受控白名单)' },
              ]}
            />
          </Form.Item>
          <Form.Item name="endpoint_url" label="服务地址 (HTTP/SSE Endpoint)">
            <Input placeholder="http://127.0.0.1:9000/mcp（stdio 可留空）" />
          </Form.Item>
          <Form.Item name="command" label="受控本地命令 (仅 stdio 白名单)">
            <Input placeholder="例如：uvx / npx（默认禁止任意命令执行）" />
          </Form.Item>
        </Form>
      </Modal>

    </div>
  );
}
