/**
 * SuperAgent GET SSE 流式读取器、Supervisor 任务对话流读取器与 sessionStorage 游标工具。
 */
import { tokenStore } from '@/shared/api/httpClient';
import { INITIAL_STREAM_DRAFT_STATE, reconcileStreamDraft } from './sseActivityReducer';
import { extractNumericCursor, parseSseStream } from './sseFrameParser';
import type { SuperAgentEventEnvelope, TaskChatResponse } from './superagentTypes';

export interface CursorExpiredPayload {
  requested_after_id: number;
  earliest_available_id: number;
  latest_event_id: number;
  action: string;
}

export interface SseReadCallbacks {
  onOpen?: () => void;
  onEvent: (envelope: SuperAgentEventEnvelope) => void;
  onCursorExpired?: (info: CursorExpiredPayload) => void;
  onDone: () => void;
  onErrorEvent?: (raw: string) => void;
}

function cursorStorageKey(projectId: number, taskId: number): string {
  return `superagent_event_cursor:${projectId}:${taskId}`;
}

export function readEventCursor(projectId: number, taskId: number): number {
  try {
    const raw = sessionStorage.getItem(cursorStorageKey(projectId, taskId));
    const parsed = raw ? Number.parseInt(raw, 10) : 0;
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
  } catch {
    return 0;
  }
}

export function writeEventCursor(projectId: number, taskId: number, cursor: number): void {
  try {
    if (cursor > 0) sessionStorage.setItem(cursorStorageKey(projectId, taskId), String(cursor));
    else sessionStorage.removeItem(cursorStorageKey(projectId, taskId));
  } catch {
    // 忽略浏览器受限存储模式下的写入异常
  }
}

/**
 * 发起带 Bearer Token 与 Last-Event-ID 的 GET SSE 订阅，解析 id/event/data 与 cursor.expired。
 */
export async function consumeTaskEventSse(
  projectId: number,
  taskId: number,
  afterId: number,
  callbacks: SseReadCallbacks,
  signal: AbortSignal,
): Promise<{ closedByDone: boolean; cursorExpired: boolean }> {
  const token = tokenStore.get();
  const url = `/api/v1/projects/${projectId}/superagent/tasks/${taskId}/events/stream?after_id=${afterId}`;
  const resp = await fetch(url, {
    method: 'GET',
    headers: {
      Accept: 'text/event-stream',
      ...(afterId > 0 ? { 'Last-Event-ID': String(afterId) } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    signal,
  });
  if (!resp.ok || !resp.body) {
    throw new Error(`事件流连接失败（HTTP ${resp.status}）`);
  }

  callbacks.onOpen?.();
  let closedByDone = false;
  let cursorExpired = false;

  for await (const frame of parseSseStream(resp.body, signal)) {
    if (frame.name === 'stream.heartbeat') continue;
    let parsed: Record<string, unknown> | null = null;
    try {
      parsed = JSON.parse(frame.data) as Record<string, unknown>;
    } catch {
      if (frame.name === 'error' || frame.name === 'stream.error') callbacks.onErrorEvent?.(frame.data);
      continue;
    }

    const evType = typeof parsed.event_type === 'string' && parsed.event_type ? parsed.event_type : frame.name;
    const payload = (parsed.payload && typeof parsed.payload === 'object'
      ? parsed.payload
      : parsed) as Record<string, unknown>;

    if (frame.name === 'done' || evType === 'stream.done') {
      closedByDone = true;
      callbacks.onDone();
      break;
    }
    if (frame.name === 'error' || evType === 'stream.error') {
      const msg = String(payload.message ?? parsed.message ?? frame.data);
      callbacks.onErrorEvent?.(msg);
      continue;
    }
    if (frame.name === 'cursor.expired' || evType === 'cursor.expired') {
      cursorExpired = true;
      callbacks.onCursorExpired?.({
        requested_after_id: Number(payload.requested_after_id ?? afterId) || 0,
        earliest_available_id: Number(payload.earliest_available_id ?? 0) || 0,
        latest_event_id: Number(payload.latest_event_id ?? 0) || 0,
        action: String(payload.action ?? 'snapshot_reset'),
      });
      break;
    }

    const seq = extractNumericCursor(parsed as Partial<SuperAgentEventEnvelope>, frame.id);
    const envelope: SuperAgentEventEnvelope = {
      ...(parsed as unknown as SuperAgentEventEnvelope),
      event_id: seq || (parsed.event_id as number | string) || (frame.id ?? 0),
      id: seq || (typeof parsed.id === 'number' ? parsed.id : 0),
      sequence: seq || undefined,
      event_type: evType,
      event_family: typeof parsed.event_family === 'string' ? parsed.event_family : evType,
      payload,
    };
    callbacks.onEvent(envelope);
  }
  return { closedByDone, cursorExpired };
}

/** 订阅单轮任务内 Supervisor 对话 SSE，对账 delta/cumulative/fallback 重置。 */
export async function streamSupervisorChat(
  projectId: number,
  taskId: number,
  body: { message: string; page_context?: Record<string, unknown> },
  onDraft: (text: string) => void,
  signal: AbortSignal,
): Promise<TaskChatResponse> {
  const token = tokenStore.get();
  const response = await fetch(`/api/v1/projects/${projectId}/superagent/tasks/${taskId}/chat/stream`, {
    method: 'POST',
    headers: {
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) throw new Error(`模型对话连接失败（HTTP ${response.status}）`);

  let draftState = INITIAL_STREAM_DRAFT_STATE;
  for await (const frame of parseSseStream(response.body, signal)) {
    if (frame.name === 'stream.heartbeat') continue;
    const raw = JSON.parse(frame.data) as Record<string, unknown>;
    const evType = typeof raw.event_type === 'string' && raw.event_type ? raw.event_type : frame.name;
    const payload = (raw.payload && typeof raw.payload === 'object' ? raw.payload : raw) as Record<string, unknown>;
    const attemptId = typeof raw.attempt_id === 'string' ? raw.attempt_id : null;

    if (frame.name === 'error' || evType === 'stream.error') {
      throw new Error(String(payload.message ?? raw.message ?? '模型对话失败'));
    }
    if (frame.name === 'completed' || evType === 'session.message.completed') {
      return raw as unknown as TaskChatResponse;
    }
    const nextState = reconcileStreamDraft(draftState, evType, payload, attemptId);
    if (nextState.text !== draftState.text || nextState.nonStreamingNotice !== draftState.nonStreamingNotice) {
      draftState = nextState;
      onDraft(draftState.text || draftState.nonStreamingNotice || '');
    } else {
      draftState = nextState;
    }
  }
  throw new Error('模型对话连接中断，请重试');
}
