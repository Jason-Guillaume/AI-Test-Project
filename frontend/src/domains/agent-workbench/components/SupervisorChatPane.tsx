/**
 * 协作工作台中栏：始终可用的 Supervisor 非阻塞对话流 + 内嵌计划摘要卡、缺失信息输入卡与审批卡。
 */
import {
  CheckCircleOutlined,
  ReloadOutlined,
  SendOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import { Alert, Button, Card, Input, Space, Tag, Typography } from 'antd';
import { useMemo, useRef, useState } from 'react';
import { reduceLiveActivity, type LiveActivityItem } from '../api/sseActivityReducer';
import type {
  HumanDecision,
  HumanRequest,
  PlanRevision,
  SuperAgentEventEnvelope,
  SuperAgentTask,
} from '../api/superagentApi';
import type { StreamConnectionState } from '../hooks/useTaskEventStream';
import { AgentActivityTimeline } from './AgentActivityTimeline';
import { AgentConversation } from './AgentConversation';
import { ConversationInlineRequests } from './ConversationInlineRequests';
import type { MessageOut } from '@/shared/api/types';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';

interface SupervisorChatPaneProps {
  task: SuperAgentTask;
  latestPlan?: PlanRevision;
  humanRequests: HumanRequest[];
  liveEvents?: SuperAgentEventEnvelope[];
  messages: MessageOut[];
  messagesLoading: boolean;
  messagesError: unknown;
  onRetryMessages: () => void;
  streamState: StreamConnectionState;
  streamCursor: number;
  streamError: string;
  onReconnectStream: () => void;
  sendingChat: boolean;
  chatDraft: string;
  onCancelChat: () => void;
  confirmingPlan: boolean;
  respondingReqId: number | null;
  onSendChat: (text: string) => Promise<boolean>;
  onConfirmPlan: (planVersion: number) => void;
  onRespondHuman: (reqId: number, decision: HumanDecision, responseJson?: Record<string, unknown>, comment?: string) => Promise<void>;
  onJumpTab: (tabKey: string, artifactId?: number) => void;
}

const STREAM_LABEL: Record<StreamConnectionState, { color: string; text: string }> = {
  idle: { color: 'default', text: '未订阅' },
  connecting: { color: 'processing', text: '连接事件流…' },
  live: { color: 'success', text: 'SSE 实时同步' },
  reconnecting: { color: 'warning', text: '断线对账续传中…' },
  closed: { color: 'default', text: '任务终态已闭合' },
  error: { color: 'error', text: '连接异常' },
};

export function SupervisorChatPane({
  task, latestPlan, humanRequests, liveEvents = [], messages, messagesLoading, messagesError, onRetryMessages,
  streamState, streamCursor, streamError, onReconnectStream, sendingChat, chatDraft, onCancelChat, confirmingPlan,
  respondingReqId, onSendChat, onConfirmPlan, onRespondHuman, onJumpTab,
}: SupervisorChatPaneProps) {
  const [chatInput, setChatInput] = useState('');
  const composingRef = useRef(false);

  const streamMeta = STREAM_LABEL[streamState];
  const planning = task.effective_team_snapshot_json.planning as { source?: string; model_id?: string; fallback_used?: boolean } | undefined;
  const recentActivities = useMemo<LiveActivityItem[]>(() => {
    let acc: LiveActivityItem[] = [];
    for (const ev of liveEvents.slice(-80)) {
      acc = reduceLiveActivity(acc, ev);
    }
    return acc.slice(-10);
  }, [liveEvents]);

  async function submitChat() {
    const trimmed = chatInput.trim();
    if (!trimmed || sendingChat) return;
    if (await onSendChat(trimmed)) setChatInput('');
  }

  return (
    <Card
      size="small"
      title={(
        <Space wrap size={6}>
          <Typography.Text strong ellipsis style={{ maxWidth: 220 }}>{task.title}</Typography.Text>
          <Tag color="cyan">{task.mode}</Tag>
          <StatusTag value={task.phase} />
        </Space>
      )}
      extra={(
        <Space size={6}>
          <Tag color={streamMeta.color} style={{ margin: 0 }}>{streamMeta.text} · #{streamCursor}</Tag>
          <Button size="small" type="text" icon={<ReloadOutlined />} onClick={onReconnectStream} aria-label="重新对账并连接事件流" />
        </Space>
      )}
    >
      <Space direction="vertical" size={10} className="atp-full-width">
        {streamError ? <Alert type="warning" showIcon message={`事件流提示：${streamError}`} /> : null}

        {latestPlan ? (
          <Card
            size="small"
            style={{ background: 'var(--atp-subtle)' }}
            title={`计划摘要 · v${latestPlan.version_no} (${latestPlan.nodes_json.length} 个 Worker 节点)`}
            extra={<StatusTag value={latestPlan.status} />}
          >
            <Space direction="vertical" size={6} className="atp-full-width">
              <Typography.Text style={{ fontSize: 12.5 }}>{latestPlan.goal}</Typography.Text>
              {planning?.source === 'model' && planning.model_id ? (
                <Tag>{planning.fallback_used ? '降级规划模型' : '规划模型'} {planning.model_id}</Tag>
              ) : planning?.source === 'manual' ? <Tag>手工计划</Tag> : null}
              <Space wrap size={6}>
                {latestPlan.nodes_json.map((n) => (
                  <Tag key={n.node_key} color="blue">{n.title} ({n.role_template})</Tag>
                ))}
              </Space>
              <Space wrap size={8}>
                {(latestPlan.status === 'draft' || task.phase === 'waiting_input') ? (
                  <Button size="small" type="primary" icon={<CheckCircleOutlined />} loading={confirmingPlan}
                    onClick={() => onConfirmPlan(latestPlan.version_no)}>
                    确认计划并启动
                  </Button>
                ) : null}
                <Button size="small" icon={<ShareAltOutlined />} onClick={() => onJumpTab('dag')}>
                  在计划图中查看/修订
                </Button>
              </Space>
            </Space>
          </Card>
        ) : null}

        <ConversationInlineRequests
          requests={humanRequests}
          respondingReqId={respondingReqId}
          onRespondHuman={onRespondHuman}
          onOpenWorkspaceTab={onJumpTab}
        />

        {recentActivities.length > 0 ? (
          <AgentActivityTimeline items={recentActivities} compact />
        ) : null}

        {messagesError ? (
          <ErrorState error={messagesError} onRetry={onRetryMessages} />
        ) : messagesLoading ? (
          <LoadingState tip="正在加载 Supervisor 对话记录…" />
        ) : (
          <AgentConversation messages={messages} running={sendingChat} draft={chatDraft} />
        )}

        <Space direction="vertical" size={6} className="atp-full-width">
          <Input.TextArea
            aria-label="向 Supervisor 提问或补充上下文"
            placeholder="后台 Worker 运行期间仍可随时向 Supervisor 追问进度、补充规则或修正上下文…"
            autoSize={{ minRows: 2, maxRows: 4 }}
            value={chatInput}
            onChange={(e) => setChatInput(e.target.value)}
            onCompositionStart={() => { composingRef.current = true; }}
            onCompositionEnd={() => { composingRef.current = false; }}
            onKeyDown={(e) => {
              const nativeComposing = (e.nativeEvent as KeyboardEvent).isComposing;
              if (e.key === 'Enter' && !e.shiftKey && !composingRef.current && !nativeComposing) {
                e.preventDefault();
                void submitChat();
              }
            }}
          />
          <Space style={{ justifyContent: 'space-between', width: '100%' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {sendingChat ? '停止本轮回复不会取消后台运行的任务' : 'Enter 发送 · Shift+Enter 换行'}
            </Typography.Text>
            {sendingChat ? (
              <Button size="small" danger onClick={onCancelChat}>停止本轮回复</Button>
            ) : (
              <Button type="primary" size="small" icon={<SendOutlined />} disabled={!chatInput.trim()} onClick={() => void submitChat()}>
                发送
              </Button>
            )}
          </Space>
        </Space>
      </Space>
    </Card>
  );
}
