import { Bubble } from '@ant-design/x';
import { Tag } from 'antd';
import type { MessageOut } from '@/shared/api/types';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { EmptyState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';
import type { ToolEvent } from '../hooks/useAgentStream';

export function AgentToolEvents({ events }: { events: ToolEvent[] }) {
  return events.map((item) => (
    <details className="atp-tool-event" key={item.id}>
      <summary>{item.name} <Tag color={item.completed ? 'success' : 'processing'}>{item.completed ? '已完成' : '执行中'}</Tag></summary>
      {item.args != null && <pre>{safeJsonStringify(item.args)}</pre>}
    </details>
  ));
}

export function AgentConversation({ messages, draft, running }: {
  messages: MessageOut[];
  draft: string;
  running: boolean;
}) {
  if (!messages.length && !running) return <EmptyState description="输入测试任务，开始会话。" />;

  return (
    <Bubble.List
      className="atp-conversation"
      roles={{
        user: { placement: 'end', variant: 'filled' },
        assistant: { placement: 'start', variant: 'outlined' },
      }}
      items={[
        ...messages.map((item) => ({
          key: item.id,
          role: item.role === 'user' ? 'user' : 'assistant',
          header: `${item.role === 'user' ? '我' : 'Agent'} · ${formatDateTime(item.created_at)}`,
          content: item.content,
          messageRender: (content: string) => <MarkdownViewer content={content} />,
          footer: item.tool_calls_json?.map((call, index) => {
            const tool = call && typeof call === 'object' ? call as Record<string, unknown> : {};
            return (
              <details className="atp-tool-event" key={index}>
                <summary>{String(tool.tool ?? tool.tool_name ?? tool.name ?? '工具调用')}</summary>
                <pre>{safeJsonStringify(call)}</pre>
              </details>
            );
          }),
        })),
        ...(running ? [{
          key: 'stream', role: 'assistant', header: 'Agent · 正在生成', content: draft, loading: !draft,
          messageRender: (content: string) => <MarkdownViewer content={content} />,
        }] : []),
      ]}
    />
  );
}
