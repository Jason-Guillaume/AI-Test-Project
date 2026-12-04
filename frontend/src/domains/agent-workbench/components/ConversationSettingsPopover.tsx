/**
 * 渐进式披露的高级设置浮层：默认隐藏调度模式、协作团队、角色模型、并发与预算参数，按需展开。
 */
import { SettingOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Divider, InputNumber, Popover, Segmented, Select, Space, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { superagentApi } from '../api/superagentApi';
import type { TaskMode, TaskModelRole } from '../api/superagentTypes';
import { TaskRoleModels } from './TaskRoleModels';
import { httpClient } from '@/shared/api/httpClient';

export interface ComposerAdvancedSettings {
  mode: TaskMode;
  teamId?: number;
  roleModelIds: Partial<Record<TaskModelRole, number>>;
  maxConcurrency: number;
  /** 知识检索：auto 自动检索授权范围；restricted 仅检索所选知识库；off 本轮不检索 */
  knowledgeRetrieval?: KnowledgeRetrievalMode;
  knowledgeScopeIds?: number[];
}
export type KnowledgeRetrievalMode = 'auto' | 'restricted' | 'off';
/** 生成提交给服务端的检索设置字段；自动模式不附加任何字段，保持服务端默认授权范围。 */
export function knowledgeContextFields(settings: ComposerAdvancedSettings): Record<string, unknown> {
  const mode = settings.knowledgeRetrieval ?? 'auto';
  if (mode === 'auto') return {};
  return { knowledge_retrieval: mode, knowledge_scope_ids: mode === 'restricted' ? settings.knowledgeScopeIds ?? [] : [] };
}

interface ConversationSettingsPopoverProps {
  projectId: number;
  organizationId?: number | null;
  value: ComposerAdvancedSettings;
  onChange: (next: ComposerAdvancedSettings) => void;
  compact?: boolean;
}

export function ConversationSettingsPopover({
  projectId, organizationId, value, onChange, compact = false,
}: ConversationSettingsPopoverProps) {
  const [open, setOpen] = useState(false);
  const teamsQuery = useQuery({
    queryKey: ['superagent', projectId, 'teams'],
    queryFn: () => superagentApi.listTeams(projectId),
    enabled: open,
  });
  const modelsQuery = useQuery({
    queryKey: ['task-role-models', organizationId],
    enabled: open && Boolean(organizationId),
    queryFn: () => httpClient.get<Array<{ id: number; name: string; model_id: string; is_active: boolean; supports_structured_output: boolean }>>(
      `/organizations/${organizationId}/models`, { params: { model_kind: 'chat' } },
    ).then((r) => r.data),
  });

  const retrievalMode = value.knowledgeRetrieval ?? 'auto';
  const basesQuery = useQuery({
    queryKey: ['superagent', projectId, 'retrieval-bases'],
    queryFn: () => httpClient.get<Array<{ id: number; name: string }>>(`/projects/${projectId}/knowledge/bases`).then((r) => r.data),
    enabled: open && retrievalMode === 'restricted',
  });
  // 切换项目时清空上一个项目的知识库范围，避免把其他项目的 ID 带入本轮请求
  useEffect(() => {
    if (value.knowledgeScopeIds?.length) onChange({ ...value, knowledgeScopeIds: [] });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  const enabledTeams = (teamsQuery.data ?? []).filter((t) => t.enabled);
  const modelOptions = (modelsQuery.data ?? [])
    .filter((entry) => entry.is_active && entry.supports_structured_output)
    .map((entry) => ({ value: entry.id, label: `${entry.name} · ${entry.model_id}` }));

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      placement="topRight"
      title="高级协作设置"
      content={(
        <Space direction="vertical" size={12} style={{ width: compact ? 310 : 380 }}>
          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
              执行策略
            </Typography.Text>
            <Segmented<TaskMode>
              size="small"
              block
              value={value.mode}
              onChange={(mode) => onChange({ ...value, mode })}
              options={[
                { label: '自动', value: 'auto' },
                { label: '仅问答', value: 'direct' },
                { label: '先规划', value: 'plan_first' },
                { label: '直接执行', value: 'execute' },
              ]}
            />
          </div>

          <div>
            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
              知识检索
            </Typography.Text>
            <Segmented<KnowledgeRetrievalMode>
              size="small"
              block
              value={retrievalMode}
              onChange={(knowledgeRetrieval) => onChange({ ...value, knowledgeRetrieval })}
              options={[
                { label: '自动', value: 'auto' },
                { label: '指定知识库', value: 'restricted' },
                { label: '关闭', value: 'off' },
              ]}
            />
            {retrievalMode === 'restricted' ? (
              <Select<number[]>
                mode="multiple"
                size="small"
                style={{ width: '100%', marginTop: 6 }}
                aria-label="选择检索知识库"
                placeholder="未选择时本轮不检索"
                loading={basesQuery.isPending}
                value={value.knowledgeScopeIds ?? []}
                onChange={(knowledgeScopeIds) => onChange({ ...value, knowledgeScopeIds })}
                optionFilterProp="label"
                options={(basesQuery.data ?? []).map((kb) => ({ value: kb.id, label: kb.name }))}
              />
            ) : null}
          </div>
          {enabledTeams.length > 0 ? (
            <div>
              <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                协作团队
              </Typography.Text>
              <Select
                size="small"
                style={{ width: '100%' }}
                aria-label="选择协作团队"
                value={value.teamId ?? enabledTeams.find((t) => t.is_default)?.id ?? enabledTeams[0]?.id}
                onChange={(teamId) => onChange({ ...value, teamId })}
                options={enabledTeams.map((t) => ({ value: t.id, label: `${t.name}${t.is_default ? '（默认）' : ''}` }))}
              />
            </div>
          ) : null}

          {organizationId ? (
            <div>
              <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                角色模型覆盖（可选）
              </Typography.Text>
              <TaskRoleModels
                roles={value.roleModelIds}
                onChange={(roleModelIds) => onChange({ ...value, roleModelIds })}
                loading={modelsQuery.isPending}
                options={modelOptions}
              />
            </div>
          ) : null}

          <Divider style={{ margin: '4px 0' }} />

          <Space wrap size={10}>
            <Space size={4}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>并发上限</Typography.Text>
              <InputNumber
                size="small" min={1} max={16} style={{ width: 64 }}
                value={value.maxConcurrency}
                onChange={(v) => onChange({ ...value, maxConcurrency: v ?? 3 })}
              />
            </Space>
          </Space>
        </Space>
      )}
    >
      <Button size="small" type="text" icon={<SettingOutlined />}>
        {compact ? '更多' : '设置'}
      </Button>
    </Popover>
  );
}
