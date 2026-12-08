/**
 * 系统管理后台 - Tool 治理页：
 * 展示只读内置工具声明、入参/出参 Schema、风险等级、受控工具调试弹窗与服务端分页工具调用审计日志表。
 */
import { BugOutlined } from '@ant-design/icons';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Button, Descriptions, Select, Space, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { adminAiApi, type PlatformToolItem } from '../api/adminAiApi';
import { AiAssetCatalogView, type AiCatalogItem } from '../components/AiAssetCatalogView';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { ToolDebugModal } from '../components/ToolDebugModal';
import { ToolLogsPanel } from '../components/ToolLogsPanel';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

interface ToolCatalogRow extends AiCatalogItem {
  tool: PlatformToolItem;
}

export function ToolsManagementPage() {
  const queryClient = useQueryClient();
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const [debugTool, setDebugTool] = useState<PlatformToolItem | null>(null);
  const [logsTotal, setLogsTotal] = useState<number | null>(null);

  const toolsQuery = useQuery({
    queryKey: queryKeys.admin.tools(activePid),
    queryFn: () => adminAiApi.listTools(activePid),
    enabled: Boolean(activePid),
  });

  const catalogItems = useMemo<ToolCatalogRow[]>(
    () =>
      (toolsQuery.data ?? []).map((t) => ({
        id: t.name,
        title: t.name,
        subtitle: t.category || t.source || 'platform_builtin',
        description: t.description || '平台内置受控工具',
        status: 'enabled',
        tags: [
          t.risk_level || 'low',
          ...(t.has_side_effects ? ['含副作用'] : ['只读']),
          ...(t.requires_approval ? ['需审批'] : []),
        ],
        meta: `权限：${t.permission || 'viewer'} · 超时 ${t.timeout_seconds ?? 30}s`,
        tool: t,
      })),
    [toolsQuery.data],
  );

  const { open, resource: inspectRow, select: setInspectRow } = useAiResourceSelection(catalogItems);
  const inspectTool = inspectRow?.tool;

  return (
    <>
      {open ? (
        <AiResourceDetail
          title={inspectTool ? `Tool 详情 · ${inspectTool.name}` : 'Tool 详情'}
          loading={toolsQuery.isFetching}
          onBack={() => setInspectRow(null)}
        >
          {inspectTool ? (
            <Space direction="vertical" className="atp-full-width" size={12}>
              <Space>
                <Button size="small" type="primary" icon={<BugOutlined />} onClick={() => setDebugTool(inspectTool)}>
                  受控调试该工具
                </Button>
              </Space>
              <Tabs
                items={[
                  {
                    key: 'meta',
                    label: '只读声明与安全边界',
                    children: (
                      <Descriptions bordered size="small" column={2}>
                        <Descriptions.Item label="工具名称">{inspectTool.name}</Descriptions.Item>
                        <Descriptions.Item label="分类">{inspectTool.category || 'platform_builtin'}</Descriptions.Item>
                        <Descriptions.Item label="风险等级">
                          <StatusTag value={inspectTool.risk_level || 'low'} />
                        </Descriptions.Item>
                        <Descriptions.Item label="最低项目角色">
                          <Tag color="blue">{inspectTool.permission || 'viewer'}</Tag>
                        </Descriptions.Item>
                        <Descriptions.Item label="副作用标记">
                          {inspectTool.has_side_effects ? <Tag color="volcano">存在副作用</Tag> : <Tag color="green">纯只读</Tag>}
                        </Descriptions.Item>
                        <Descriptions.Item label="人工审批策略">
                          {inspectTool.requires_approval ? <Tag color="warning">强制人工审批</Tag> : <Tag>受权限控制自动放行</Tag>}
                        </Descriptions.Item>
                        <Descriptions.Item label="描述说明" span={2}>
                          {inspectTool.description || '-'}
                        </Descriptions.Item>
                      </Descriptions>
                    ),
                  },
                  {
                    key: 'input-schema',
                    label: '入参 Schema',
                    children: (
                      <CodeEditor
                        title="入参 JSON Schema"
                        language="json"
                        readOnly
                        height={300}
                        value={safeJsonStringify(inspectTool.json_schema ?? inspectTool.parameters ?? inspectTool.schema ?? {})}
                      />
                    ),
                  },
                  {
                    key: 'return-contract',
                    label: '出参契约',
                    children: (
                      <CodeEditor
                        title="出参 Return Contract"
                        language="json"
                        readOnly
                        height={240}
                        value={safeJsonStringify(inspectTool.return_contract ?? { description: '结构化 JSON 响应' })}
                      />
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
            title="Tool 管理"
            subtitle="审计平台只读内置工具声明、入参/出参 Schema、受控工具调试与服务端分页审计日志"
            extra={
              <Select
                size="small"
                style={{ width: 220 }}
                value={activePid || undefined}
                onChange={setProjectId}
                options={projects.map((p) => ({ value: p.id, label: `${p.name} (${p.key})` }))}
              />
            }
          />
          <Tabs
            items={[
              {
                key: 'catalog',
                label: `内置工具声明 (${catalogItems.length})`,
                children: (
                  <AiAssetCatalogView
                    items={catalogItems}
                    loading={toolsQuery.isFetching}
                    error={toolsQuery.error}
                    onRetry={toolsQuery.refetch}
                    onInspect={setInspectRow}
                    renderCardActions={(row) => (
                      <Button size="small" type="link" icon={<BugOutlined />} onClick={() => setDebugTool(row.tool)}>
                        调试
                      </Button>
                    )}
                    columns={[
                      { title: '工具名称', dataIndex: 'title' },
                      { title: '分类', dataIndex: 'subtitle', width: 130 },
                      { title: '风险等级', width: 95, render: (_, r) => <StatusTag value={r.tool.risk_level || 'low'} /> },
                      {
                        title: '副作用 / 审批',
                        width: 150,
                        render: (_, r) => (
                          <Space size={4}>
                            {r.tool.has_side_effects ? <Tag color="volcano">写操作</Tag> : <Tag color="green">只读</Tag>}
                            {r.tool.requires_approval ? <Tag color="warning">需审批</Tag> : null}
                          </Space>
                        ),
                      },
                      { title: '最低角色', width: 90, render: (_, r) => <Tag>{r.tool.permission || 'viewer'}</Tag> },
                      {
                        title: '操作',
                        width: 160,
                        render: (_, r) => (
                          <Space size={4}>
                            <Button size="small" type="link" onClick={() => setInspectRow(r)}>Schema</Button>
                            <Button size="small" type="link" icon={<BugOutlined />} onClick={() => setDebugTool(r.tool)}>调试</Button>
                          </Space>
                        ),
                      },
                    ]}
                  />
                ),
              },
              {
                key: 'logs',
                label: `工具调用审计日志${logsTotal !== null ? ` (${logsTotal})` : ''}`,
                children: <ToolLogsPanel projectId={activePid} onTotalChange={setLogsTotal} />,
              },
            ]}
          />
        </div>
      )}

      <ToolDebugModal
        projectId={activePid}
        tool={debugTool}
        onClose={() => setDebugTool(null)}
        onExecuted={() => void queryClient.invalidateQueries({ queryKey: ['admin', 'tool-logs-paged', activePid] })}
      />
    </>
  );
}
