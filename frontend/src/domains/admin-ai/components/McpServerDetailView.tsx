/**
 * MCP Server 详情视图组件：展示元信息、发现 Diff 摘要、逐工具策略控制与受控调试入口。
 */
import { ApiOutlined, BugOutlined, DeleteOutlined, EditOutlined } from '@ant-design/icons';
import { Alert, Button, Descriptions, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import { useMemo } from 'react';
import type { McpDiscoverResponse, McpToolPolicy } from '../api/adminAiApi';
import type { McpToolInspectItem } from './McpToolDebugModal';
import type { McpServerOut } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

function normalizeTools(raw: unknown[]): McpToolInspectItem[] {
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

function readToolPolicy(server: McpServerOut, toolName: string): McpToolPolicy {
  const raw = (server.tool_policies_json ?? {})[toolName];
  if (raw && typeof raw === 'object') return raw as McpToolPolicy;
  return {};
}

export function McpServerDetailView({
  server,
  discoverResult,
  discoverLoading,
  serverToggleLoading,
  toolToggleLoading,
  policySaving,
  onDiscover,
  onEdit,
  onDelete,
  onToggleServer,
  onToggleTool,
  onUpdateToolPolicy,
  onDebugTool,
}: {
  server: McpServerOut;
  discoverResult?: McpDiscoverResponse | null;
  discoverLoading: boolean;
  serverToggleLoading: boolean;
  toolToggleLoading: boolean;
  policySaving: boolean;
  onDiscover: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onToggleServer: (enabled: boolean) => void;
  onToggleTool: (toolName: string, enabled: boolean) => void;
  onUpdateToolPolicy: (toolName: string, policy: McpToolPolicy) => void;
  onDebugTool: (tool: McpToolInspectItem) => void;
}) {
  const discoveredList = useMemo(() => normalizeTools(server.discovered_tools ?? []), [server.discovered_tools]);
  const disabledSet = useMemo(() => new Set(server.disabled_tools ?? []), [server.disabled_tools]);

  const diff = discoverResult?.diff ?? (discoverResult?.added_tools || discoverResult?.removed_tools
    ? {
        added_tools: discoverResult.added_tools ?? [],
        removed_tools: discoverResult.removed_tools ?? [],
        unchanged_tools: discoverResult.unchanged_tools ?? [],
      }
    : null);

  return (
    <Space direction="vertical" className="atp-full-width" size={14}>
      <Space wrap>
        <Button size="small" type="primary" icon={<EditOutlined />} onClick={onEdit}>编辑配置</Button>
        <Button size="small" icon={<ApiOutlined />} loading={discoverLoading} onClick={onDiscover}>重新发现工具</Button>
        <Button size="small" danger icon={<DeleteOutlined />} onClick={onDelete}>安全删除</Button>
      </Space>

      {discoverResult && !discoverResult.ok ? (
        <Alert type="error" showIcon message={discoverResult.detail || 'MCP 工具发现失败'} />
      ) : null}
      {discoverResult?.ok && diff ? (
        <Alert
          type="success"
          showIcon
          message="工具发现刷新完成（差异对比）"
          description={
            <Space direction="vertical" size={4}>
              <Space wrap>
                <Tag color="green">新增工具 ({diff.added_tools.length})</Tag>
                {diff.added_tools.map((n) => <Tag key={`add-${n}`} color="green">{n}</Tag>)}
              </Space>
              <Space wrap>
                <Tag color="red">移除工具 ({diff.removed_tools.length})</Tag>
                {diff.removed_tools.map((n) => <Tag key={`rm-${n}`} color="red">{n}</Tag>)}
              </Space>
              <Space wrap>
                <Tag>未变工具 ({diff.unchanged_tools.length})</Tag>
                {diff.unchanged_tools.slice(0, 8).map((n) => <Tag key={`uc-${n}`}>{n}</Tag>)}
              </Space>
            </Space>
          }
        />
      ) : null}

      <Descriptions bordered size="small" column={2}>
        <Descriptions.Item label="服务名称">{server.name}</Descriptions.Item>
        <Descriptions.Item label="传输协议"><Tag>{server.transport}</Tag></Descriptions.Item>
        <Descriptions.Item label="Endpoint / 命令" span={2}>
          {server.endpoint_url || server.command || '-'}
        </Descriptions.Item>
        <Descriptions.Item label="最低角色 / 超时">
          <Space><Tag color="blue">{server.required_role}</Tag><span>{server.timeout_seconds}s</span></Space>
        </Descriptions.Item>
        <Descriptions.Item label="服务启用开关">
          <Space>
            <Switch size="small" checked={server.enabled} loading={serverToggleLoading} onChange={onToggleServer} />
            <StatusTag value={server.enabled ? 'enabled' : 'disabled'} />
          </Space>
        </Descriptions.Item>
        <Descriptions.Item label="最近连通时间" span={2}>
          {formatDateTime(server.last_connected_at, '未连接')}
        </Descriptions.Item>
        {server.last_error ? (
          <Descriptions.Item label="最近异常" span={2}>
            <Typography.Text type="danger">{server.last_error}</Typography.Text>
          </Descriptions.Item>
        ) : null}
      </Descriptions>

      {discoveredList.length === 0 ? (
        <EmptyState description="尚未发现远程工具，请确保服务已启用后点击「重新发现工具」。" />
      ) : (
        <Table<McpToolInspectItem>
          size="small"
          rowKey="name"
          pagination={false}
          dataSource={discoveredList}
          columns={[
            { title: '工具名称', dataIndex: 'name', width: 170, render: (v: string) => <Tag color="blue">{v}</Tag> },
            { title: '工具说明', dataIndex: 'description', ellipsis: true, render: (v?: string) => v || '-' },
            {
              title: '风险等级',
              width: 145,
              render: (_, row) => {
                const pol = readToolPolicy(server, row.name);
                return (
                  <Select
                    size="small"
                    style={{ width: 130 }}
                    disabled={policySaving}
                    value={pol.risk_level ?? 'side_effect_high'}
                    onChange={(risk_level) => onUpdateToolPolicy(row.name, { ...pol, risk_level })}
                    options={[
                      { value: 'read_only', label: '只读 (read_only)' },
                      { value: 'side_effect_low', label: '低副作用' },
                      { value: 'side_effect_high', label: '高危副作用' },
                    ]}
                  />
                );
              },
            },
            {
              title: '需审批',
              width: 85,
              render: (_, row) => {
                const pol = readToolPolicy(server, row.name);
                const checked = pol.requires_approval ?? (pol.risk_level ? pol.risk_level !== 'read_only' : true);
                return (
                  <Switch
                    size="small"
                    checked={checked}
                    loading={policySaving}
                    onChange={(requires_approval) => onUpdateToolPolicy(row.name, { ...pol, requires_approval })}
                  />
                );
              },
            },
            {
              title: '启用',
              width: 75,
              render: (_, row) => {
                const pol = readToolPolicy(server, row.name);
                const isEnabled = !disabledSet.has(row.name) && pol.enabled !== false;
                return (
                  <Switch
                    size="small"
                    checked={isEnabled}
                    loading={toolToggleLoading}
                    onChange={(enabled) => onToggleTool(row.name, enabled)}
                  />
                );
              },
            },
            {
              title: '调试',
              width: 85,
              render: (_, row) => (
                <Button size="small" type="link" icon={<BugOutlined />} onClick={() => onDebugTool(row)}>
                  调试
                </Button>
              ),
            },
          ]}
        />
      )}
    </Space>
  );
}
