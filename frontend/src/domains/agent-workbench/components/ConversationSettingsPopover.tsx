/**
 * 渐进式披露的高级设置浮层：默认隐藏调度模式、协作团队、角色模型、并发与预算参数，按需展开。
 */
import { SettingOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Divider, InputNumber, Popover, Segmented, Select, Space, Typography } from 'antd';
import { useState } from 'react';
import { superagentApi } from '../api/superagentApi';
import type { TaskMode, TaskModelRole } from '../api/superagentTypes';
import { TaskRoleModels } from './TaskRoleModels';
import { httpClient } from '@/shared/api/httpClient';

export interface ComposerAdvancedSettings {
  mode: TaskMode;
  teamId?: number;
  roleModelIds: Partial<Record<TaskModelRole, number>>;
  maxConcurrency: number;
  tokenBudget: number;
  costBudgetUsd: number;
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
            <Space size={4}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>Token 预算</Typography.Text>
              <InputNumber
                size="small" min={4096} max={2000000} step={8000} style={{ width: 98 }}
                value={value.tokenBudget}
                onChange={(v) => onChange({ ...value, tokenBudget: v ?? 120000 })}
              />
            </Space>
            <Space size={4}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>成本上限($)</Typography.Text>
              <InputNumber
                size="small" min={0} max={1000} step={1} style={{ width: 72 }}
                value={value.costBudgetUsd}
                onChange={(v) => onChange({ ...value, costBudgetUsd: v ?? 5 })}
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
