/**
 * SuperAgent 轮次断线重连（游标 SSE）与持久化活动历史查询 API。
 * 严格区分「重连观察流（GET events/stream）」与「提交新轮次（POST messages/stream）」，
 * 防止网络抖动或页面刷新导致重复提交用户消息与重复创建 Agent 任务。
 */
import { httpClient, tokenStore } from '@/shared/api/httpClient';
import { ConversationStreamError, type ConversationStreamDone } from './conversationApi';
import { reduceLiveActivity, type LiveActivityItem } from './sseActivityReducer';
import { extractNumericCursor, normalizeSseEnvelope, parseSseStream } from './sseFrameParser';
import type { SuperAgentEventEnvelope } from './superagentTypes';

export const ACTIVE_TURN_PHASES = new Set(['accepted', 'queued', 'running', 'pending', 'waiting_approval']);

export interface ConversationTurnProjection {
  turn_id: number;
  client_message_id: string;
  phase: string;
  user_message_id?: number | null;
  assistant_message_id?: number | null;
  task_id?: number | null;
  history_available: boolean;
  history_unavailable_reason?: string | null;
  event_count: number;
  latest_event_id: number;
}

export interface ConversationEventsHistoryResponse {
  project_id: number;
  session_id: number;
  turn_id?: number | null;
  client_message_id?: string | null;
  history_available: boolean;
  history_unavailable_reason?: string | null;
  retention_days: number;
  earliest_event_id: number | null;
  latest_event_id: number | null;
  has_more: boolean;
  items: SuperAgentEventEnvelope[];
  turns?: ConversationTurnProjection[];
}

export interface TurnSnapshotPayload {
  turn_id?: number;
  client_message_id: string;
  phase: string;
  user_message_id?: number | null;
  assistant_message_id?: number | null;
  task_id?: number | null;
  task_phase?: string | null;
  reply?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  latest_event_id?: number | null;
  history_available?: boolean;
  reset?: boolean;
}

export interface CursorExpiredPayload {
  requested_after_id: number;
  earliest_available_id: number | null;
  latest_event_id: number | null;
  action?: string;
  turn_id?: number;
}

function cursorStorageKey(projectId: number, sessionId: number, clientMessageId: string): string {
  return `atp_turn_cursor:${projectId}:${sessionId}:${clientMessageId}`;
}

export function readStoredTurnCursor(projectId: number, sessionId: number, clientMessageId: string): number {
  try {
    const raw = sessionStorage.getItem(cursorStorageKey(projectId, sessionId, clientMessageId));
    const parsed = raw ? Number(raw) : 0;
    return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0;
  } catch {
    return 0;
  }
}

export function writeStoredTurnCursor(projectId: number, sessionId: number, clientMessageId: string, cursor: number): void {
  if (!Number.isFinite(cursor) || cursor <= 0) return;
  try {
    sessionStorage.setItem(cursorStorageKey(projectId, sessionId, clientMessageId), String(Math.floor(cursor)));
  } catch {
    // 忽略隐私模式或存储配额异常
  }
}

export function clearStoredTurnCursor(projectId: number, sessionId: number, clientMessageId: string): void {
  try {
    sessionStorage.removeItem(cursorStorageKey(projectId, sessionId, clientMessageId));
  } catch {
    // 忽略异常
  }
}

export function findActiveTurn(turns?: ConversationTurnProjection[]): ConversationTurnProjection | null {
  if (!turns || turns.length === 0) return null;
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    if (ACTIVE_TURN_PHASES.has(turns[i].phase)) return turns[i];
  }
  return null;
}

/** 将会话级持久化活动事件按轮次关联到对应助手消息 ID，供历史会话展开查看 Tool/Skill/MCP/委派记录。 */
export function buildHistoricalActivitiesByMessage(
  history?: ConversationEventsHistoryResponse | null,
): Record<number, LiveActivityItem[]> {
  if (!history || !Array.isArray(history.items) || history.items.length === 0) return {};
  const turnToAssistantMsg = new Map<number, number>();
  for (const t of history.turns ?? []) {
    if (typeof t.turn_id === 'number' && typeof t.assistant_message_id === 'number') {
      turnToAssistantMsg.set(t.turn_id, t.assistant_message_id);
    }
  }
  const grouped: Record<number, LiveActivityItem[]> = {};
  const seenByMsg = new Map<number, Set<string>>();
  for (const rawEv of history.items) {
    const rawTurnId = rawEv.turn_id ?? (rawEv.payload?.turn_id as number | undefined);
    const turnId = typeof rawTurnId === 'number' ? rawTurnId : Number(rawTurnId);
    if (!Number.isFinite(turnId) || turnId <= 0) continue;
    const msgId = turnToAssistantMsg.get(turnId);
    if (typeof msgId !== 'number') continue;
    const seen = seenByMsg.get(msgId) ?? new Set<string>();
    seenByMsg.set(msgId, seen);
    const dedupKey = rawEv.event_id ? String(rawEv.event_id) : (rawEv.cursor != null ? `c:${rawEv.cursor}` : '');
    if (dedupKey && seen.has(dedupKey)) continue;
    if (dedupKey) seen.add(dedupKey);
    grouped[msgId] = reduceLiveActivity(grouped[msgId] ?? [], rawEv);
  }
  return grouped;
}

export const conversationReconnectApi = {
  getSessionEvents: (
    projectId: number,
    sessionId: number,
    params?: { turn_id?: number; client_message_id?: string; include_task_events?: boolean; after_id?: number; limit?: number },
  ) =>
    httpClient
      .get<ConversationEventsHistoryResponse>(
        `/projects/${projectId}/superagent/conversations/${sessionId}/events`,
        { params: { include_task_events: true, limit: 300, ...params } },
      )
      .then((r) => r.data),

  getTurnEvents: (
    projectId: number,
    sessionId: number,
    clientMessageId: string,
    params?: { include_task_events?: boolean; after_id?: number; limit?: number },
  ) =>
    httpClient
      .get<ConversationEventsHistoryResponse>(
        `/projects/${projectId}/superagent/conversations/${sessionId}/turns/${encodeURIComponent(clientMessageId)}/events`,
        { params: { include_task_events: true, limit: 300, ...params } },
      )
      .then((r) => r.data),
};

export async function streamTurnReconnect(
  projectId: number,
  sessionId: number,
  clientMessageId: string,
  options: { afterId?: number; lastEventId?: number | string | null },
  callbacks: {
    onCursorExpired?: (payload: CursorExpiredPayload) => void;
    onSnapshot?: (snapshot: TurnSnapshotPayload) => void;
    onToken?: (reply: string) => void;
    onEnvelope?: (envelope: SuperAgentEventEnvelope, numericCursor: number | null) => void;
    onTaskCreated?: (info: { task_id: number; task_phase?: string }) => void;
  },
  signal: AbortSignal,
): Promise<ConversationStreamDone> {
  const token = tokenStore.get();
  const afterId = Math.max(0, Math.floor(options.afterId ?? 0));
  const qs = new URLSearchParams({ after_id: String(afterId) });
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  if (options.lastEventId != null && String(options.lastEventId).trim() !== '' && String(options.lastEventId) !== '0') {
    headers['Last-Event-ID'] = String(options.lastEventId);
  } else if (afterId > 0) {
    headers['Last-Event-ID'] = String(afterId);
  }

  const response = await fetch(
    `/api/v1/projects/${projectId}/superagent/conversations/${sessionId}/turns/${encodeURIComponent(clientMessageId)}/events/stream?${qs.toString()}`,
    { method: 'GET', headers, signal },
  );
  if (!response.ok || !response.body) {
    let code = `HTTP_${response.status}`;
    let msg = `重连对话流失败（HTTP ${response.status}）`;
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

    const numericCursor = typeof envelope.cursor === 'number'
      ? envelope.cursor
      : extractNumericCursor({ event_id: frame.id ?? envelope.event_id, id: envelope.id });

    if (frame.name === 'cursor.expired' || evType === 'cursor.expired') {
      callbacks.onCursorExpired?.(evPayload as unknown as CursorExpiredPayload);
      continue;
    }
    if (frame.name === 'turn.snapshot' || evType === 'turn.snapshot') {
      callbacks.onSnapshot?.(evPayload as unknown as TurnSnapshotPayload);
      continue;
    }

    callbacks.onEnvelope?.(envelope, numericCursor);

    if (frame.name === 'token' && typeof raw.reply === 'string') {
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
  throw new ConversationStreamError('STREAM_INTERRUPTED', '重连对话流意外中断，正在尝试恢复');
}
