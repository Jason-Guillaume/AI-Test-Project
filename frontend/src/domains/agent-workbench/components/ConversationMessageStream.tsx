/**
 * SuperAgent 共享对话消息流组件：
 * - 展示持久化时间线消息、流式 Supervisor 回答、知识库引用来源；
 * - 当会话关联了协作任务时，展示紧凑的任务摘要卡片与内嵌人工补充/审批卡片，避免大块表单打断对话节奏。
 */
import {
  CheckCircleOutlined,
  CloseCircleOutlined,
  FileSearchOutlined,
  PauseCircleOutlined,
  ShareAltOutlined,
} from '@ant-design/icons';
import { Button, Card, Input, Space, Spin, Tag, Typography } from 'antd';
import { useState } from 'react';
import type { ConversationMessage } from '../api/conversationApi';
import type { HumanDecision, HumanRequest, PlanRevision, SuperAgentTask, WorkerRun } from '../api/superagentTypes';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface ConversationMessageStreamProps {
  messages: ConversationMessage[];
  streaming: boolean;
  streamDraft: string;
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

export function ConversationMessageStream({
  messages, streaming, streamDraft, pendingUserText, task, latestPlan, workers = [],
  humanRequests = [], confirmingPlan, respondingReqId, onConfirmPlan, onRespondHuman,
  onPauseTask, onOpenWorkspaceTab, compact = false,
}: ConversationMessageStreamProps) {
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const pendingReqs = humanRequests.filter((r) => r.status === 'pending');
  const runningWorkers = workers.filter((w) => ['running', 'ready', 'review_pending'].includes(w.phase));
  const showTaskCard = Boolean(task && (latestPlan || workers.length > 0 || task.phase === 'planning'));

  return (
    <div className="atp-chat-stream" data-compact={compact}>
      {messages.map((msg) => {
        const isUser = msg.role === 'user';
        const citations = Array.isArray(msg.structured_output?.citations)
          ? (msg.structured_output.citations as Array<Record<string, unknown>>)
          : [];
        return (
          <div key={msg.id} className="atp-chat-turn" data-role={isUser ? 'user' : 'assistant'}>
            <div className="atp-chat-meta">
              <Typography.Text strong className="atp-chat-author">
                {isUser ? '你' : 'Supervisor'}
              </Typography.Text>
              {msg.created_at ? (
                <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                  {formatDateTime(msg.created_at)}
                </Typography.Text>
              ) : null}
            </div>
            <div className="atp-chat-bubble" data-role={isUser ? 'user' : 'assistant'}>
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
      })}

      {showTaskCard && task ? (
        <Card size="small" className="atp-task-summary-card">
          <div className="atp-task-summary-head">
            <Space wrap size={6}>
              <Typography.Text strong>
                任务计划{latestPlan ? ` · v${latestPlan.version_no}` : ''}
              </Typography.Text>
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
              <Button
                size="small" type="primary" icon={<CheckCircleOutlined />}
                loading={confirmingPlan} onClick={() => onConfirmPlan(latestPlan.version_no)}
              >
                确认计划并启动
              </Button>
            ) : null}
            {onOpenWorkspaceTab ? (
              <>
                <Button size="small" type="link" style={{ padding: 0 }} icon={<ShareAltOutlined />} onClick={() => onOpenWorkspaceTab('dag')}>
                  查看计划
                </Button>
                <Button size="small" type="link" style={{ padding: 0 }} onClick={() => onOpenWorkspaceTab('workers')}>
                  查看执行进度
                </Button>
                <Button size="small" type="link" style={{ padding: 0 }} onClick={() => onOpenWorkspaceTab('artifacts')}>
                  查看草稿
                </Button>
              </>
            ) : null}
            {onPauseTask && ['running', 'planning'].includes(task.phase) ? (
              <Button size="small" type="link" style={{ padding: 0 }} icon={<PauseCircleOutlined />} onClick={onPauseTask}>
                暂停
              </Button>
            ) : null}
          </Space>
        </Card>
      ) : null}

      {pendingReqs.map((req) => (
        <Card key={req.id} size="small" className="atp-inline-request-card">
          <Space direction="vertical" size={6} className="atp-full-width">
            <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
              <Typography.Text strong>{req.title}</Typography.Text>
              <StatusTag value={req.risk_level} />
            </Space>
            <Typography.Text style={{ fontSize: 13.5 }}>{req.prompt}</Typography.Text>
            {req.impact_summary ? (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>影响范围：{req.impact_summary}</Typography.Text>
            ) : null}
            {req.request_type === 'missing_input' && onRespondHuman ? (
              <Space.Compact className="atp-full-width">
                <Input
                  size="small"
                  aria-label={`回复 ${req.title}`}
                  placeholder="补充业务规则或参数后继续执行…"
                  value={answers[req.id] ?? ''}
                  onChange={(e) => setAnswers((p) => ({ ...p, [req.id]: e.target.value }))}
                />
                <Button
                  size="small" type="primary" loading={respondingReqId === req.id}
                  disabled={!(answers[req.id] ?? '').trim()}
                  onClick={() => {
                    const val = (answers[req.id] ?? '').trim();
                    void onRespondHuman(req.id, 'submit', { rule: val, answer: val }, val);
                  }}
                >
                  提交并继续
                </Button>
              </Space.Compact>
            ) : req.request_type === 'artifact_review' && onOpenWorkspaceTab ? (
              <Button
                size="small" type="primary" icon={<FileSearchOutlined />}
                onClick={() => onOpenWorkspaceTab('artifacts', req.artifact_id ?? undefined)}
              >
                审阅产物草稿
              </Button>
            ) : onRespondHuman ? (
              <Space size={8}>
                <Button
                  size="small" type="primary" icon={<CheckCircleOutlined />} loading={respondingReqId === req.id}
                  onClick={() => void onRespondHuman(req.id, 'approve', undefined, '工作台批准')}
                >
                  批准执行
                </Button>
                <Button
                  size="small" danger icon={<CloseCircleOutlined />} loading={respondingReqId === req.id}
                  onClick={() => void onRespondHuman(req.id, 'reject', undefined, '工作台拒绝')}
                >
                  拒绝
                </Button>
              </Space>
            ) : null}
          </Space>
        </Card>
      ))}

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
          </div>
          <div className="atp-chat-bubble" data-role="assistant" data-streaming="true">
            {streamDraft ? <MarkdownViewer content={streamDraft} /> : <Typography.Text type="secondary">正在思考…</Typography.Text>}
          </div>
        </div>
      ) : null}
    </div>
  );
}
