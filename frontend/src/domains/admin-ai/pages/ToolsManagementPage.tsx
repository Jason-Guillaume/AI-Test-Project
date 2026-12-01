/**
 * 系统管理后台 - Tool 管理页面（ARTEX 风格卡片/列表双视图 + 参数 Schema 与风险权限详情抽屉）。
 */
import { useQuery } from '@tanstack/react-query';
import { Button, Descriptions, Select, Tabs, Tag } from 'antd';
import { useMemo } from 'react';
import { adminAiApi, type PlatformToolItem } from '@/domains/admin-ai/api/adminAiApi';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { AiAssetCatalogView, type AiCatalogItem } from '@/domains/admin-ai/components/AiAssetCatalogView';
import { queryKeys } from '@/shared/api/queryKeys';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type ToolRow = PlatformToolItem & AiCatalogItem;

export function ToolsManagementPage() {
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const toolsQuery = useQuery({
    queryKey: queryKeys.admin.tools(activePid),
    queryFn: () => adminAiApi.listTools(activePid),
    enabled: Boolean(activePid),
  });

  const catalogItems = useMemo<ToolRow[]>(
    () =>
      (toolsQuery.data ?? []).map((t) => ({
        ...t,
        id: t.name,
        title: t.name,
        subtitle: t.category || t.source || 'platform_builtin',
        description: t.description || '平台受控工具',
        status: 'enabled',
        tags: [t.risk_level || 'low', ...(t.requires_approval ? ['需审批'] : ['只读/安全'])],
        meta: t.source || 'builtin',
      })),
    [toolsQuery.data],
  );

  const { open, resource: inspectTool, select: setInspectTool } = useAiResourceSelection(catalogItems);

  if (open) return (
    <AiResourceDetail title={inspectTool ? `Tool 详情 · ${inspectTool.name}` : 'Tool 详情'} loading={toolsQuery.isFetching} onBack={() => setInspectTool(null)}>
        {inspectTool ? (
          <Tabs
            items={[
              {
                key: 'meta',
                label: '基础信息与权限',
                children: (
                  <Descriptions bordered size="small" column={1}>
                    <Descriptions.Item label="工具名称">{inspectTool.name}</Descriptions.Item>
                    <Descriptions.Item label="描述">{inspectTool.description || '-'}</Descriptions.Item>
                    <Descriptions.Item label="风险等级">
                      <StatusTag value={inspectTool.risk_level || 'low'} />
                    </Descriptions.Item>
                    <Descriptions.Item label="副作用审批策略">
                      {inspectTool.requires_approval ? '必须经人工审批确认后执行' : '只读/低风险，受项目权限控制自动放行'}
                    </Descriptions.Item>
                  </Descriptions>
                ),
              },
              {
                key: 'schema',
                label: '参数 Schema 与示例',
                children: (
                  <CodeEditor
                    title="JSON Schema"
                    language="json"
                    readOnly
                    height={320}
                    value={safeJsonStringify(inspectTool.parameters ?? inspectTool.schema ?? {})}
                  />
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
        title="Tool 管理"
        subtitle="审计平台注册的全部内置与 MCP 扩展工具、入参 Schema、风险分级与审批拦截策略"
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

      <AiAssetCatalogView
        items={catalogItems}
        loading={toolsQuery.isFetching}
        error={toolsQuery.error}
        onRetry={toolsQuery.refetch}
        onInspect={setInspectTool}
        columns={[
          { title: '工具名称', dataIndex: 'name' },
          { title: '分类 / 来源', dataIndex: 'subtitle', width: 150 },
          { title: '风险等级', width: 100, render: (_, r) => <StatusTag value={r.risk_level || 'low'} /> },
          {
            title: '审批要求',
            width: 100,
            render: (_, r) => (r.requires_approval ? <Tag color="warning">需审批</Tag> : <Tag color="green">免审批</Tag>),
          },
          {
            title: '操作',
            width: 90,
            render: (_, r) => (
              <Button size="small" type="link" onClick={() => setInspectTool(r)}>
                查看 Schema
              </Button>
            ),
          },
        ]}
      />

    </div>
  );
}
