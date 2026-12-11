import { Bubble } from '@ant-design/x';
import { Tag } from 'antd';
import { memo, useMemo } from 'react';
import type { MessageOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { EmptyState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';
import type { ToolEvent } from '../hooks/useAgentStream';

const BUBBLE_ROLES = {
  user: { placement: 'end' as const, variant: 'filled' as const },
  assistant: { placement: 'start' as const, variant: 'outlined' as const },
};

const renderMarkdown = (content: string) => <MarkdownViewer content={content} />;

export function AgentToolEvents({ events }: { events: ToolEvent[] }) {
  return events.map((item) => (
    <details className="atp-tool-event" key={item.id}>
      <summary>{item.name} <Tag color={item.completed ? 'success' : 'processing'}>{item.completed ? '已完成' : '执行中'}</Tag></summary>
      {item.args != null && <pre>{safeJsonStringify(item.args)}</pre>}
    </details>
  ));
}

const HistoryMessageList = memo(function HistoryMessageList({ messages }: { messages: MessageOut[] }) {
  const items = useMemo(
    () =>
      messages.map((item) => ({
        key: item.id,
        role: item.role === 'user' ? 'user' : 'assistant',
        header: `${item.role === 'user' ? '我' : 'Agent'} · ${formatDateTime(item.created_at)}`,
        content: item.content,
        messageRender: renderMarkdown,
        footer: item.tool_calls_json?.map((call, index) => {
          const tool = call && typeof call === 'object' ? (call as Record<string, unknown>) : {};
          return (
            <details className="atp-tool-event" key={index}>
              <summary>{String(tool.tool ?? tool.tool_name ?? tool.name ?? '工具调用')}</summary>
              <pre>{safeJsonStringify(call)}</pre>
            </details>
          );
        }),
      })),
    [messages],
  );
  if (!items.length) return null;
  return <Bubble.List className="atp-conversation" roles={BUBBLE_ROLES} items={items} />;
});

const StreamingMessageBubble = memo(function StreamingMessageBubble({ draft }: { draft: string }) {
  return (
    <Bubble
      placement="start"
      variant="outlined"
      header="Agent · 正在生成"
      content={draft}
      loading={!draft}
      messageRender={renderMarkdown}
    />
  );
});

export function AgentConversation({ messages, draft, running }: {
  messages: MessageOut[];
  draft: string;
  running: boolean;
}) {
  if (!messages.length && !running) return <EmptyState description="输入测试任务，开始会话。" />;

  return (
    <div className="atp-conversation-stack">
      <HistoryMessageList messages={messages} />
      {running ? <StreamingMessageBubble draft={draft} /> : null}
    </div>
  );
}
