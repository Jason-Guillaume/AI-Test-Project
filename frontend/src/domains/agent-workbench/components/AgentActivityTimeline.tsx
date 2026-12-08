/**
 * 基于 @ant-design/x ThoughtChain 的实时 Agent 活动时间线组件：
 * 在对话流内紧凑展示上下文解析、RAG 检索诊断、Skill 按需加载、工具调用（含脱敏参数/结果展开）、
 * 模型降级重置与 Worker 委派状态，遵循明暗主题 Design Token。
 */
import {
  BulbOutlined,
  DatabaseOutlined,
  DeploymentUnitOutlined,
  FolderOpenOutlined,
  RobotOutlined,
  SafetyOutlined,
  ToolOutlined,
} from '@ant-design/icons';
import { ThoughtChain, type ThoughtChainItem } from '@ant-design/x';
import { Alert, Space, Tag, Typography } from 'antd';
import { useMemo, useState, type ReactNode } from 'react';
import type { ActivityKind, LiveActivityItem } from '../api/sseActivityReducer';
import { safeJsonStringify } from '@/shared/lib/formatters';

interface AgentActivityTimelineProps {
  items: LiveActivityItem[];
  nonStreamingNotice?: string | null;
  fallbackNotice?: string | null;
  compact?: boolean;
}

const KIND_ICONS: Record<ActivityKind, ReactNode> = {
  context: <FolderOpenOutlined />,
  rag: <DatabaseOutlined />,
  skill: <BulbOutlined />,
  model: <RobotOutlined />,
  tool: <ToolOutlined />,
  delegation: <DeploymentUnitOutlined />,
  human: <SafetyOutlined />,
};

function renderDetailPreview(detail?: Record<string, unknown>): ReactNode {
  if (!detail || Object.keys(detail).length === 0) return null;
  return (
    <pre
      style={{
        margin: 0,
        padding: '6px 8px',
        fontSize: 11.5,
        lineHeight: 1.45,
        maxHeight: 180,
        overflow: 'auto',
        borderRadius: 6,
        background: 'var(--atp-subtle)',
        border: '1px solid var(--atp-border)',
        whiteSpace: 'pre-wrap',
        wordBreak: 'break-word',
      }}
    >
      {safeJsonStringify(detail, 2)}
    </pre>
  );
}

export function AgentActivityTimeline({
  items,
  nonStreamingNotice,
  fallbackNotice,
  compact = false,
}: AgentActivityTimelineProps) {
  const [expandedKeys, setExpandedKeys] = useState<string[]>([]);

  const chainItems = useMemo<ThoughtChainItem[]>(
    () =>
      items.map((item) => ({
        key: item.key,
        status: item.status,
        icon: KIND_ICONS[item.kind],
        title: (
          <Typography.Text strong style={{ fontSize: compact ? 12 : 12.5 }}>
            {item.title}
          </Typography.Text>
        ),
        description: item.description ? (
          <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
            {item.description}
          </Typography.Text>
        ) : undefined,
        extra: (item.badge || item.durationMs !== undefined) ? (
          <Space size={4} wrap>
            {item.badge ? (
              <Tag color={item.status === 'error' ? 'warning' : 'cyan'} style={{ margin: 0, fontSize: 11 }}>
                {item.badge}
              </Tag>
            ) : null}
            {item.durationMs !== undefined ? (
              <Tag style={{ margin: 0, fontSize: 11 }}>{item.durationMs}ms</Tag>
            ) : null}
          </Space>
        ) : undefined,
        content: renderDetailPreview(item.detail),
      })),
    [compact, items],
  );

  if (chainItems.length === 0 && !nonStreamingNotice && !fallbackNotice) return null;

  return (
    <div
      style={{
        marginBottom: 8,
        padding: compact ? '6px 8px' : '8px 10px',
        borderRadius: 8,
        background: 'var(--atp-subtle)',
        border: '1px solid var(--atp-border)',
      }}
    >
      <Space direction="vertical" size={6} style={{ width: '100%' }}>
        {fallbackNotice ? (
          <Alert type="warning" showIcon banner message={fallbackNotice} style={{ borderRadius: 6 }} />
        ) : null}
        {nonStreamingNotice ? (
          <Alert type="info" showIcon banner message={nonStreamingNotice} style={{ borderRadius: 6 }} />
        ) : null}
        {chainItems.length > 0 ? (
          <ThoughtChain
            size="small"
            items={chainItems}
            collapsible={{ expandedKeys, onExpand: setExpandedKeys }}
          />
        ) : null}
      </Space>
    </div>
  );
}
