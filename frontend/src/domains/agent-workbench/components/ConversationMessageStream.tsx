/**
 * SuperAgent 共享对话消息流组件：
 * - 支持轻量「加载更早消息」与上滚触发分页、滚动锚点保持与错误重试；
 * - 展示持久化时间线消息、流式 Supervisor 回答、知识库引用来源与紧凑任务摘要卡片；
 * - 委托 ConversationInlineRequests 渲染内嵌人工补充、审批与不确定态对账卡片。
 */
import {
  CheckCircleOutlined,
  HistoryOutlined,
  PauseCircleOutlined,
  ReloadOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import { Alert, Button, Card, Space, Spin, Tag, Typography } from 'antd';
import { memo, useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import type { ConversationMessage } from '../api/conversationApi';
import type { LiveActivityItem } from '../api/sseActivityReducer';
import type { HumanDecision, HumanRequest, PlanRevision, SuperAgentTask, WorkerRun } from '../api/superagentTypes';
import { AgentActivityTimeline } from './AgentActivityTimeline';
import { ConversationInlineRequests } from './ConversationInlineRequests';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface ConversationMessageStreamProps {
  messages: ConversationMessage[];
  hasMore?: boolean;
  loadingEarlier?: boolean;
  earlierError?: string | null;
  onLoadEarlier?: () => void | Promise<void>;
  streaming: boolean;
  streamDraft: string;
  nonStreamingNotice?: string | null;
  fallbackNotice?: string | null;
  liveActivities?: LiveActivityItem[];
  activityHistory?: { loading: boolean; failed: boolean; load: () => void };
  historicalActivitiesByMessageId?: Record<number, LiveActivityItem[]>;
  pendingUserText?: string;
  task?: SuperAgentTask;
  latestPlan?: PlanRevision;
  workers?: WorkerRun[];
  humanRequests?: HumanRequest[];
  confirmingPlan?: boolean;
  respondingReqId?: number | null;
  onConfirmPlan?: (planVersion: number) => void;
  onRespondHuman?: (
    reqId: number, decision: HumanDecision, responseJson?: Record<string, unknown>, comment?: string,
  ) => Promise<void>;
  onPauseTask?: () => void;
  onOpenWorkspaceTab?: (tabKey: string, artifactId?: number) => void;
  compact?: boolean;
}

const ConversationMessageItem = memo(function ConversationMessageItem({
  msg,
  histActivities,
  compact,
}: {
  msg: ConversationMessage;
  histActivities: LiveActivityItem[];
  compact: boolean;
}) {
  const isUser = msg.role === 'user';
  const citations = Array.isArray(msg.structured_output?.citations)
    ? (msg.structured_output.citations as Array<Record<string, unknown>>)
    : [];
  return (
    <div className="atp-chat-turn" data-role={isUser ? 'user' : 'assistant'}>
      <div className="atp-chat-meta">
        <Typography.Text strong className="atp-chat-author">{isUser ? '你' : 'Supervisor'}</Typography.Text>
        {msg.created_at ? (
          <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{formatDateTime(msg.created_at)}</Typography.Text>
        ) : null}
      </div>
      <div className="atp-chat-bubble" data-role={isUser ? 'user' : 'assistant'}>
        {histActivities.length > 0 ? (
          <AgentActivityTimeline items={histActivities} compact={compact} />
        ) : null}
        <MarkdownViewer content={msg.content} />
        {citations.length > 0 ? (
          <Space wrap size={4} style={{ marginTop: 8 }}>
            {citations.slice(0, 4).map((c, idx) => (
              <Tag key={idx} color="cyan" style={{ margin: 0, fontSize: 11 }}>
                引用：{String(c.document_title ?? c.title ?? c.chunk_id ?? `#${idx + 1}`)}
              </Tag>
            ))}
          </Space>
        ) : null}
      </div>
    </div>
  );
});

const EMPTY_ACTIVITIES: LiveActivityItem[] = [];

export function ConversationMessageStream({
  messages, hasMore = false, loadingEarlier = false, earlierError = null, onLoadEarlier,
  streaming, streamDraft, nonStreamingNotice, fallbackNotice, liveActivities = [],
  historicalActivitiesByMessageId = {}, activityHistory,
  pendingUserText, task, latestPlan, workers = [],
  humanRequests = [], confirmingPlan, respondingReqId, onConfirmPlan, onRespondHuman,
  onPauseTask, onOpenWorkspaceTab, compact = false,
}: ConversationMessageStreamProps) {
  const streamRef = useRef<HTMLDivElement | null>(null);
  const anchorRef = useRef<{ height: number; top: number; firstId: number } | null>(null);
  const runningWorkers = workers.filter((w) => ['running', 'ready', 'review_pending'].includes(w.phase));
  const showTaskCard = Boolean(task && (latestPlan || workers.length > 0 || task.phase === 'planning'));

  const triggerLoadEarlier = useCallback(() => {
    if (!onLoadEarlier || loadingEarlier || !hasMore) return;
    const scroller = streamRef.current?.parentElement;
    if (scroller && messages[0]) {
      anchorRef.current = { height: scroller.scrollHeight, top: scroller.scrollTop, firstId: messages[0].id };
    }
    void onLoadEarlier();
  }, [hasMore, loadingEarlier, messages, onLoadEarlier]);

  const scrollStateRef = useRef({ hasMore, loadingEarlier, earlierError, triggerLoadEarlier });
  scrollStateRef.current = { hasMore, loadingEarlier, earlierError, triggerLoadEarlier };

  useLayoutEffect(() => {
    const anchor = anchorRef.current;
    const scroller = streamRef.current?.parentElement;
    if (!anchor || !scroller || !messages[0] || messages[0].id >= anchor.firstId) return;
    scroller.scrollTop = anchor.top + (scroller.scrollHeight - anchor.height);
    anchorRef.current = null;
  }, [messages]);

  // 仅在滚动容器存在或 hasMore 切换时绑定一次监听，回调内通过 ref 读取最新状态，彻底消除流式渲染反复重绑
  useEffect(() => {
    const scroller = streamRef.current?.parentElement;
    if (!scroller || !hasMore) return;
    const onScroll = () => {
      const state = scrollStateRef.current;
      if (scroller.scrollTop <= 36 && state.hasMore && !state.loadingEarlier && !state.earlierError) {
        state.triggerLoadEarlier();
      }
    };
    scroller.addEventListener('scroll', onScroll, { passive: true });
    return () => scroller.removeEventListener('scroll', onScroll);
  }, [hasMore]);

  return (
    <div ref={streamRef} className="atp-chat-stream" data-compact={compact}>
      {activityHistory && (
        <Button size="small" type="text" loading={activityHistory.loading} onClick={activityHistory.load}>
          {activityHistory.failed ? '加载失败，重试' : '加载更早的活动记录'}
        </Button>
      )}
      {hasMore && onLoadEarlier ? (
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6, paddingBlock: 4 }}>
          {earlierError ? (
            <Alert
              type="warning"
              showIcon
              message="加载更早消息失败"
              action={<Button size="small" icon={<ReloadOutlined />} onClick={triggerLoadEarlier}>重试</Button>}
            />
          ) : (
            <Button size="small" type="text" icon={<HistoryOutlined />} loading={loadingEarlier} onClick={triggerLoadEarlier}>
              {loadingEarlier ? '正在加载更早消息…' : '加载更早消息'}
            </Button>
          )}
        </div>
      ) : null}

      {messages.map((msg) => (
        <ConversationMessageItem
          key={msg.id}
          msg={msg}
          histActivities={msg.role !== 'user' ? (historicalActivitiesByMessageId[msg.id] ?? EMPTY_ACTIVITIES) : EMPTY_ACTIVITIES}
          compact={compact}
        />
      ))}

      {showTaskCard && task ? (
        <Card size="small" className="atp-task-summary-card">
          <div className="atp-task-summary-head">
            <Space wrap size={6}>
              <Typography.Text strong>任务计划{latestPlan ? ` · v${latestPlan.version_no}` : ''}</Typography.Text>
              <Typography.Text type="secondary">
                {workers.length > 0
                  ? `${runningWorkers.length > 0 ? `${runningWorkers.length} 个并行执行中 / ` : ''}共 ${workers.length} 个节点`
                  : '正在生成结构化执行计划'}
              </Typography.Text>
            </Space>
            <StatusTag value={task.phase} />
          </div>
          <Space wrap size={8} style={{ marginTop: 8 }}>
            {latestPlan && (latestPlan.status === 'draft' || task.phase === 'waiting_input') && onConfirmPlan ? (
              <Button size="small" type="primary" icon={<CheckCircleOutlined />} loading={confirmingPlan} onClick={() => onConfirmPlan(latestPlan.version_no)}>
                确认计划并启动
              </Button>
            ) : null}
            {onOpenWorkspaceTab ? (
              <>
                <Button size="small" type="link" style={{ padding: 0 }} icon={<ShareAltOutlined />} onClick={() => onOpenWorkspaceTab('dag')}>查看计划</Button>
                <Button size="small" type="link" style={{ padding: 0 }} onClick={() => onOpenWorkspaceTab('workers')}>查看执行进度</Button>
                <Button size="small" type="link" style={{ padding: 0 }} onClick={() => onOpenWorkspaceTab('artifacts')}>查看草稿</Button>
              </>
            ) : null}
            {onPauseTask && ['running', 'planning'].includes(task.phase) ? (
              <Button size="small" type="link" style={{ padding: 0 }} icon={<PauseCircleOutlined />} onClick={onPauseTask}>暂停</Button>
            ) : null}
          </Space>
        </Card>
      ) : null}

      <ConversationInlineRequests
        requests={humanRequests}
        respondingReqId={respondingReqId}
        onRespondHuman={onRespondHuman}
        onOpenWorkspaceTab={onOpenWorkspaceTab}
      />

      {streaming && pendingUserText ? (
        <div className="atp-chat-turn" data-role="user">
          <div className="atp-chat-meta"><Typography.Text strong className="atp-chat-author">你</Typography.Text></div>
          <div className="atp-chat-bubble" data-role="user"><MarkdownViewer content={pendingUserText} /></div>
        </div>
      ) : null}

      {streaming ? (
        <div className="atp-chat-turn" data-role="assistant">
          <div className="atp-chat-meta">
            <Typography.Text strong className="atp-chat-author">Supervisor</Typography.Text>
            <Spin size="small" />
            {nonStreamingNotice ? <Tag color="processing" style={{ margin: 0, fontSize: 11 }}>非流式等待中</Tag> : null}
          </div>
          <div className="atp-chat-bubble" data-role="assistant" data-streaming="true">
            <AgentActivityTimeline
              items={liveActivities}
              nonStreamingNotice={nonStreamingNotice}
              fallbackNotice={fallbackNotice}
              compact={compact}
            />
            {streamDraft ? (
              <MarkdownViewer content={streamDraft} />
            ) : (
              <Typography.Text type="secondary">
                {nonStreamingNotice || '正在思考…'}
              </Typography.Text>
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}
