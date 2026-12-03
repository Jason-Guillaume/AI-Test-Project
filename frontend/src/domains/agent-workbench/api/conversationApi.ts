/**
 * SuperAgent 统一持久会话 API 与 SSE 流式读取器。
 * 供对话首页（TaskComposerPage）、三栏工作台（AgentWorkbenchPage）与全局上下文助手（SuperAgentPanel）共用。
 */
import { httpClient, tokenStore } from '@/shared/api/httpClient';
import type { TaskMode, TaskModelRole } from './superagentTypes';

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
  client_message_id: string;
  session_id: number;
  phase: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled' | string;
  user_message_id?: number | null;
  assistant_message_id?: number | null;
  task_id?: number | null;
  task_phase?: string | null;
  task_created?: boolean;
  reply?: string | null;
  error_code?: string | null;
  error_message?: string | null;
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

async function* parseSseFrames(body: ReadableStream<Uint8Array>, signal: AbortSignal) {
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split(/\r?\n\r?\n/);
      buffer = chunks.pop() ?? '';
      for (const chunk of chunks) {
        let eventName = 'message';
        const lines: string[] = [];
        for (const line of chunk.split(/\r?\n/)) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim();
          else if (line.startsWith('data:')) lines.push(line.slice(5).trim());
        }
        if (lines.length) yield { name: eventName, data: lines.join('\n') };
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

export async function streamConversationMessage(
  projectId: number,
  sessionId: number,
  payload: ConversationSendPayload,
  callbacks: {
    onAccepted?: (info: { client_message_id: string; user_message_id?: number; phase?: string }) => void;
    onToken: (reply: string) => void;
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

  for await (const frame of parseSseFrames(response.body, signal)) {
    const data = JSON.parse(frame.data) as Record<string, unknown>;
    if (frame.name === 'accepted' && typeof data.client_message_id === 'string') {
      callbacks.onAccepted?.({
        client_message_id: data.client_message_id,
        user_message_id: typeof data.user_message_id === 'number' ? data.user_message_id : undefined,
        phase: typeof data.phase === 'string' ? data.phase : undefined,
      });
    } else if (frame.name === 'token' && typeof data.reply === 'string') {
      callbacks.onToken(data.reply);
    } else if (frame.name === 'task_created' && typeof data.task_id === 'number') {
      callbacks.onTaskCreated?.({
        task_id: data.task_id,
        task_phase: typeof data.task_phase === 'string' ? data.task_phase : undefined,
      });
    } else if (frame.name === 'error') {
      throw new ConversationStreamError(
        String(data.code ?? 'CONVERSATION_STREAM_FAILED'),
        String(data.message ?? '对话响应失败，请重试'),
      );
    } else if (frame.name === 'done') {
      return data as unknown as ConversationStreamDone;
    }
  }
  throw new ConversationStreamError('STREAM_INTERRUPTED', '对话流意外中断，可点击重试继续');
}
