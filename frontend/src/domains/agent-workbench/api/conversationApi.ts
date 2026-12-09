/**
 * SuperAgent 统一持久会话 API 与 SSE 流式读取器。
 * 供对话首页（TaskComposerPage）、三栏工作台（AgentWorkbenchPage）与全局上下文助手（SuperAgentPanel）共用。
 */
import { httpClient, tokenStore } from '@/shared/api/httpClient';
import type { Paginated, Schemas } from '@/shared/api/types';
import { normalizeSseEnvelope, parseSseStream } from './sseFrameParser';
import type { SuperAgentEventEnvelope, TaskMode, TaskModelRole } from './superagentTypes';

export type ConversationTurnCancelOut = Schemas['ConversationTurnCancelOut'];

export interface ConversationSummary {
  id: number;
  project_id: number;
  user_id: number;
  title: string;
  status: 'active' | 'archived' | string;
  active_task_id: number | null;
  active_task_phase: string | null;
  active_task_status: string | null;
  active_task_mode: string | null;
  running_worker_count: number;
  pending_human_requests_count: number;
  page_context_json: Record<string, unknown>;
  pinned_context_json: Record<string, unknown>;
  last_message_preview: string;
  last_activity_at: string | null;
  revision: number;
  clarification_pending: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface ConversationMessage {
  id: number;
  role: 'user' | 'assistant' | 'system' | string;
  content: string;
  structured_output?: Record<string, unknown> | null;
  job_id?: number | null;
  trace_id?: string | null;
  token_count?: number;
  usage_source?: string;
  created_at: string | null;
}

export interface ConversationLinkedTask {
  id: number;
  title: string;
  mode: string;
  phase: string;
  status: string;
  current_plan_version: number;
}

export interface ConversationMessagesPageResponse {
  messages: ConversationMessage[];
  has_more: boolean;
  next_before_cursor: string | null;
  page_size: number;
}

export interface ConversationDetailResponse {
  conversation: ConversationSummary;
  messages: ConversationMessage[];
  has_more: boolean;
  next_before_cursor: string | null;
  page_size: number;
  tasks: ConversationLinkedTask[];
  has_active_chat_model: boolean;
}

export interface ConversationSendPayload {
  message: string;
  mode?: TaskMode;
  page_context?: Record<string, unknown> | null;
  team_id?: number | null;
  role_model_ids?: Partial<Record<TaskModelRole, number>>;
  max_concurrency?: number;
  token_budget?: number;
  cost_budget_usd?: number;
  idempotency_key?: string;
  client_message_id?: string;
}

export interface ConversationTurnStatusResponse {
  turn_id?: number | null;
  client_message_id: string;
  session_id: number;
  phase: 'pending' | 'accepted' | 'queued' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled' | string;
  attempt_epoch?: number;
  user_message_id?: number | null;
  assistant_message_id?: number | null;
  task_id?: number | null;
  task_phase?: string | null;
  task_created?: boolean;
  reply?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  latest_event_id?: number | null;
  history_available?: boolean;
  result?: ConversationStreamDone | null;
}

export interface ConversationStreamDone {
  session_id: number;
  client_message_id?: string;
  turn_phase?: string;
  idempotent_reused?: boolean;
  task_id?: number | null;
  task_phase?: string | null;
  task_created?: boolean;
  message_id?: number;
  user_message_id?: number;
  reply?: string;
  clarification_pending?: boolean;
  proposal?: {
    kind?: 'plan_change';
    action?: 'pause' | 'resume' | 'cancel' | 'retry';
    change_kind?: string;
    summary?: string;
    worker_id: number | null;
    plan_version: number;
    preview?: { summary?: string; risk?: string; target_node_key?: string };
  } | null;
}

export class ConversationStreamError extends Error {
  code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

export const conversationApi = {
  list: (
    projectId: number,
    params?: { q?: string; include_archived?: boolean; limit?: number },
  ) =>
    httpClient
      .get<ConversationSummary[]>(`/projects/${projectId}/superagent/conversations`, { params })
      .then((r) => r.data),

  listPaged: (
    projectId: number,
    params?: { page?: number; page_size?: number; keyword?: string; include_archived?: boolean },
  ) =>
    httpClient
      .get<Paginated<ConversationSummary>>(`/projects/${projectId}/superagent/conversations/paged`, { params })
      .then((r) => r.data),

  create: (
    projectId: number,
    body?: {
      title?: string;
      page_context?: Record<string, unknown> | null;
      pinned_context?: Record<string, unknown> | null;
    },
  ) =>
    httpClient
      .post<ConversationSummary>(`/projects/${projectId}/superagent/conversations`, body ?? {})
      .then((r) => r.data),

  get: (projectId: number, sessionId: number, params?: { before?: string; limit?: number }) =>
    httpClient
      .get<ConversationDetailResponse>(`/projects/${projectId}/superagent/conversations/${sessionId}`, { params })
      .then((r) => r.data),

  listMessages: (projectId: number, sessionId: number, params?: { before?: string; limit?: number }) =>
    httpClient
      .get<ConversationMessagesPageResponse>(
        `/projects/${projectId}/superagent/conversations/${sessionId}/messages`,
        { params },
      )
      .then((r) => r.data),

  getTurnStatus: (projectId: number, sessionId: number, clientMessageId: string) =>
    httpClient
      .get<ConversationTurnStatusResponse>(
        `/projects/${projectId}/superagent/conversations/${sessionId}/turns/${encodeURIComponent(clientMessageId)}`,
      )
      .then((r) => r.data),

  cancelTurn: (projectId: number, sessionId: number, clientMessageId: string) =>
    httpClient
      .post<ConversationTurnCancelOut>(
        `/projects/${projectId}/superagent/conversations/${sessionId}/turns/${encodeURIComponent(clientMessageId)}/cancel`,
      )
      .then((r) => r.data),

  update: (
    projectId: number,
    sessionId: number,
    body: {
      title?: string;
      status?: 'active' | 'archived';
      pinned_context?: Record<string, unknown> | null;
      expected_revision?: number;
    },
  ) =>
    httpClient
      .patch<ConversationSummary>(
        `/projects/${projectId}/superagent/conversations/${sessionId}`,
        body,
      )
      .then((r) => r.data),
};

export async function streamConversationMessage(
  projectId: number,
  sessionId: number,
  payload: ConversationSendPayload,
  callbacks: {
    onAccepted?: (info: { client_message_id: string; user_message_id?: number; phase?: string }) => void;
    onToken?: (reply: string) => void;
    onEnvelope?: (envelope: SuperAgentEventEnvelope) => void;
    onTaskCreated?: (info: { task_id: number; task_phase?: string }) => void;
  },
  signal: AbortSignal,
): Promise<ConversationStreamDone> {
  const token = tokenStore.get();
  const response = await fetch(
    `/api/v1/projects/${projectId}/superagent/conversations/${sessionId}/messages/stream`,
    {
      method: 'POST',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(payload),
      signal,
    },
  );
  if (!response.ok || !response.body) {
    let code = `HTTP_${response.status}`;
    let msg = `发送对话失败（HTTP ${response.status}）`;
    try {
      const parsed = (await response.json()) as { code?: string; message?: string; detail?: string };
      if (parsed.code) code = parsed.code;
      if (parsed.message || parsed.detail) msg = String(parsed.message || parsed.detail);
    } catch {
      // 保持默认错误说明
    }
    throw new ConversationStreamError(code, msg);
  }

  for await (const frame of parseSseStream(response.body, signal)) {
    if (frame.name === 'stream.heartbeat') continue;
    const raw = JSON.parse(frame.data) as Record<string, unknown>;
    const envelope = normalizeSseEnvelope(raw, frame.name, frame.id);
    const evType = envelope.event_type;
    const evPayload = envelope.payload;

    if (evType === 'stream.heartbeat') continue;
    callbacks.onEnvelope?.(envelope);

    if (frame.name === 'accepted' || evType === 'turn.accepted') {
      const cid = String(evPayload.client_message_id ?? raw.client_message_id ?? '');
      if (cid) {
        const uid = evPayload.user_message_id ?? raw.user_message_id;
        const phase = evPayload.phase ?? raw.phase;
        callbacks.onAccepted?.({
          client_message_id: cid,
          user_message_id: typeof uid === 'number' ? uid : undefined,
          phase: typeof phase === 'string' ? phase : undefined,
        });
      }
    } else if (frame.name === 'token' && typeof raw.reply === 'string') {
      callbacks.onToken?.(raw.reply);
    } else if (frame.name === 'task_created' || evType === 'task.created') {
      const tid = evPayload.task_id ?? raw.task_id;
      if (typeof tid === 'number') {
        const tp = evPayload.task_phase ?? raw.task_phase;
        callbacks.onTaskCreated?.({ task_id: tid, task_phase: typeof tp === 'string' ? tp : undefined });
      }
    } else if (frame.name === 'error' || evType === 'stream.error') {
      const code = String(evPayload.code ?? raw.code ?? 'CONVERSATION_STREAM_FAILED');
      const msg = String(evPayload.message ?? raw.message ?? '对话响应失败，请重试');
      throw new ConversationStreamError(code, msg);
    } else if (frame.name === 'done' || evType === 'stream.done') {
      return raw as unknown as ConversationStreamDone;
    }
  }
  throw new ConversationStreamError('STREAM_INTERRUPTED', '对话流意外中断，可点击重试继续');
}
