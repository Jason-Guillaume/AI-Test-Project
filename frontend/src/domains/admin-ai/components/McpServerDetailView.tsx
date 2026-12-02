/**
 * MCP Server 详情视图组件：展示服务元信息、启停开关以及已发现远程工具的独立启停管理表。
 */
import { ApiOutlined } from '@ant-design/icons';
import { Button, Descriptions, Space, Switch, Table, Tag, Typography } from 'antd';
import { useMemo } from 'react';
import type { McpServerOut } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

interface DiscoveredToolItem {
  name: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
}

function normalizeTools(raw: unknown[]): DiscoveredToolItem[] {
  return raw.map((t, idx) => {
    if (typeof t === 'object' && t !== null) {
      const obj = t as Record<string, unknown>;
      return {
        name: String(obj.name ?? `tool-${idx + 1}`),
        description: obj.description ? String(obj.description) : '',
        inputSchema:
          typeof obj.inputSchema === 'object' && obj.inputSchema !== null
            ? (obj.inputSchema as Record<string, unknown>)
            : undefined,
      };
    }
    return { name: String(t) };
  });
}

export function McpServerDetailView({
  server,
  discoverLoading,
  serverToggleLoading,
  toolToggleLoading,
  onDiscover,
  onToggleServer,
  onToggleTool,
}: {
  server: McpServerOut;
  discoverLoading: boolean;
  serverToggleLoading: boolean;
  toolToggleLoading: boolean;
  onDiscover: () => void;
  onToggleServer: (enabled: boolean) => void;
  onToggleTool: (toolName: string, enabled: boolean) => void;
}) {
  const discoveredList = useMemo(() => normalizeTools(server.discovered_tools ?? []), [server.discovered_tools]);
  const disabledSet = useMemo(() => new Set(server.disabled_tools ?? []), [server.disabled_tools]);

  return (
    <Space direction="vertical" className="atp-full-width" size={14}>
      <Descriptions bordered size="small" column={2}>
        <Descriptions.Item label="服务名称">{server.name}</Descriptions.Item>
        <Descriptions.Item label="传输协议"><Tag>{server.transport}</Tag></Descriptions.Item>
        <Descriptions.Item label="Endpoint / 命令" span={2}>
          {server.endpoint_url || server.command || '-'}
        </Descriptions.Item>
        <Descriptions.Item label="服务启用开关">
          <Space>
            <Switch size="small" checked={server.enabled} loading={serverToggleLoading} onChange={onToggleServer} />
            <StatusTag value={server.enabled ? 'enabled' : 'disabled'} />
          </Space>
        </Descriptions.Item>
        <Descriptions.Item label="最近连通时间">
          {formatDateTime(server.last_connected_at, '未连接')}
        </Descriptions.Item>
        {server.last_error ? (
          <Descriptions.Item label="最近异常" span={2}>
            <Typography.Text type="danger">{server.last_error}</Typography.Text>
          </Descriptions.Item>
        ) : null}
      </Descriptions>

      <div className="atp-toolbar">
        <Typography.Text strong>已发现工具列表（支持单工具独立启停）</Typography.Text>
        <Button size="small" icon={<ApiOutlined />} loading={discoverLoading} onClick={onDiscover}>
          重新发现工具
        </Button>
      </div>

      {discoveredList.length === 0 ? (
        <EmptyState description="尚未发现远程工具，请确保服务已启用后点击「重新发现工具」。" />
      ) : (
        <Table<DiscoveredToolItem>
          size="small"
          rowKey="name"
          pagination={false}
          dataSource={discoveredList}
          columns={[
            { title: '工具名称', dataIndex: 'name', width: 200, render: (v: string) => <Tag color="blue">{v}</Tag> },
            { title: '工具说明', dataIndex: 'description', ellipsis: true, render: (v?: string) => v || '-' },
            {
              title: '入参 Schema 摘要',
              ellipsis: true,
              render: (_, row) => (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {row.inputSchema ? safeJsonStringify(row.inputSchema, 0).slice(0, 120) : '-'}
                </Typography.Text>
              ),
            },
            {
              title: '独立启用',
              width: 100,
              render: (_, row) => (
                <Switch
                  size="small"
                  checked={!disabledSet.has(row.name)}
                  loading={toolToggleLoading}
                  onChange={(enabled) => onToggleTool(row.name, enabled)}
                />
              ),
            },
          ]}
        />
      )}
    </Space>
  );
}
