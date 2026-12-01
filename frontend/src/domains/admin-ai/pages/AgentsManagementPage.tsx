/**
 * 系统管理后台 - Agent 管理页面（ARTEX 风格卡片/列表双视图 + 能力/权限/预算详情抽屉）。
 */
import { useQuery } from '@tanstack/react-query';
import { Button, Descriptions, Select, Space, Tabs, Tag } from 'antd';
import { useMemo } from 'react';
import { adminAiApi } from '@/domains/admin-ai/api/adminAiApi';
import { AiResourceDetail, useAiResourceSelection } from '../components/AiResourceDetail';
import { AiAssetCatalogView, type AiCatalogItem } from '@/domains/admin-ai/components/AiAssetCatalogView';
import { queryKeys } from '@/shared/api/queryKeys';
import type { AgentConfigOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { StatusTag } from '@/shared/components/StatusTag';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

type AgentRow = AgentConfigOut & AiCatalogItem;

export function AgentsManagementPage() {
  const { projects, projectId, setProjectId } = useWorkspace();
  const activePid = projectId ?? projects[0]?.id ?? 0;

  const agentsQuery = useQuery({
    queryKey: queryKeys.admin.agents(activePid),
    queryFn: () => adminAiApi.listAgents(activePid),
    enabled: Boolean(activePid),
  });

  const catalogItems = useMemo<AgentRow[]>(
    () =>
      (agentsQuery.data ?? []).map((a) => ({
        ...a,
        title: a.name,
        subtitle: a.slug,
        description: a.description,
        status: a.enabled ? 'enabled' : 'disabled',
        tags: [
          `工具 ${a.allowed_tools.length}`,
          `预算 ${a.token_budget}`,
          ...(a.require_approval_for_side_effects ? ['审批拦截'] : []),
        ],
        meta: `最大工具调用 ${a.max_tool_calls} 次`,
      })),
    [agentsQuery.data],
  );

  const { open, resource: inspectAgent, select: setInspectAgent } = useAiResourceSelection(catalogItems);

  if (open) return (
    <AiResourceDetail title={inspectAgent ? `Agent 详情 · ${inspectAgent.name}` : 'Agent 详情'} loading={agentsQuery.isFetching} onBack={() => setInspectAgent(null)}>
        {inspectAgent ? (
          <Tabs
            items={[
              {
                key: 'overview',
                label: '基础信息与治理策略',
                children: (
                  <Descriptions bordered size="small" column={2}>
                    <Descriptions.Item label="名称">{inspectAgent.name}</Descriptions.Item>
                    <Descriptions.Item label="标识 Slug">{inspectAgent.slug}</Descriptions.Item>
                    <Descriptions.Item label="Token 预算">{inspectAgent.token_budget}</Descriptions.Item>
                    <Descriptions.Item label="最大模型/工具调用">
                      {inspectAgent.max_model_calls} / {inspectAgent.max_tool_calls}
                    </Descriptions.Item>
                    <Descriptions.Item label="副作用审批" span={2}>
                      {inspectAgent.require_approval_for_side_effects ? (
                        <Tag color="warning">强制人工审批</Tag>
                      ) : (
                        <Tag>自动放行</Tag>
                      )}
                    </Descriptions.Item>
                    <Descriptions.Item label="能力说明" span={2}>
                      {inspectAgent.description || '-'}
                    </Descriptions.Item>
                  </Descriptions>
                ),
              },
              {
                key: 'permissions',
                label: '工具与技能授权',
                children: (
                  <Space direction="vertical" style={{ width: '100%' }} size={12}>
                    <div>
                      <div style={{ fontWeight: 600, marginBottom: 6 }}>授权工具列表：</div>
                      <Space wrap>{inspectAgent.allowed_tools.map((t) => <Tag key={t} color="blue">{t}</Tag>)}</Space>
                    </div>
                    <div>
                      <div style={{ fontWeight: 600, marginBottom: 6 }}>授权技能列表：</div>
                      <Space wrap>
                        {inspectAgent.allowed_skills.length > 0
                          ? inspectAgent.allowed_skills.map((s) => <Tag key={s} color="purple">{s}</Tag>)
                          : <Tag>按会话动态加载</Tag>}
                      </Space>
                    </div>
                  </Space>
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
        title="Agent 管理"
        subtitle="治理基于 Pydantic AI 的智能体配置、工具白名单、技能范围、Token 预算与高风险审批策略"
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
        loading={agentsQuery.isFetching}
        error={agentsQuery.error}
        onRetry={agentsQuery.refetch}
        onInspect={setInspectAgent}
        columns={[
          { title: 'Agent 名称', dataIndex: 'name' },
          { title: 'Slug', dataIndex: 'slug', width: 150, render: (v: string) => <Tag>{v}</Tag> },
          { title: '允许工具数', width: 100, render: (_, r) => r.allowed_tools.length },
          { title: 'Token 预算', dataIndex: 'token_budget', width: 110 },
          { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <StatusTag value={v} /> },
          {
            title: '操作',
            width: 90,
            render: (_, r) => (
              <Button size="small" type="link" onClick={() => setInspectAgent(r)}>
                详情
              </Button>
            ),
          },
        ]}
      />

    </div>
  );
}
