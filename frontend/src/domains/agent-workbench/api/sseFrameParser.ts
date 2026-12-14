/**
 * SuperAgent 统一 SSE 帧解析与事件信封归一化工具（支持 id/event/data 与心跳注释过滤）。
 */
import { reduceLiveActivity, type LiveActivityItem } from './sseActivityReducer.ts';
import type { SuperAgentEventEnvelope } from './superagentTypes';

export interface ParsedSseFrame {
  id?: string;
  name: string;
  data: string;
}

/** 解析标准 SSE 字节流（支持 id/event/data 与注释心跳帧）。 */
export async function* parseSseStream(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
): AsyncGenerator<ParsedSseFrame> {
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? '';
      for (const block of blocks) {
        let name = 'message';
        let id: string | undefined;
        const dataLines: string[] = [];
        for (const rawLine of block.split(/\r?\n/)) {
          if (!rawLine || rawLine.startsWith(':')) continue;
          if (rawLine.startsWith('id:')) id = rawLine.slice(3).trim();
          else if (rawLine.startsWith('event:')) name = rawLine.slice(6).trim();
          else if (rawLine.startsWith('data:')) dataLines.push(rawLine.slice(5).trimStart());
        }
        if (dataLines.length > 0) {
          yield { id, name, data: dataLines.join('\n') };
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}

export function extractNumericCursor(envelope: Partial<SuperAgentEventEnvelope>, frameId?: string): number {
  const candidates: Array<unknown> = [envelope.sequence, envelope.id, envelope.event_id, frameId];
  for (const raw of candidates) {
    if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) return raw;
    if (typeof raw === 'string') {
      const cleaned = raw.startsWith('evt_') ? raw.slice(4) : raw;
      if (/^\d+$/.test(cleaned)) {
        const parsed = Number.parseInt(cleaned, 10);
        if (parsed > 0) return parsed;
      }
    }
  }
  return 0;
}

export function normalizeSseEnvelope(
  raw: Record<string, unknown>,
  frameName: string,
  frameId?: string,
): SuperAgentEventEnvelope {
  const payload = raw.payload && typeof raw.payload === 'object'
    ? (raw.payload as Record<string, unknown>)
    : raw;
  const eventType = typeof raw.event_type === 'string' && raw.event_type ? raw.event_type : frameName;
  const eventFamily = typeof raw.event_family === 'string' && raw.event_family ? raw.event_family : eventType;
  const seq = extractNumericCursor(raw as Partial<SuperAgentEventEnvelope>, frameId);
  return {
    schema_version: typeof raw.schema_version === 'string' ? raw.schema_version : '1.0',
    event_id: (raw.event_id as number | string | undefined) ?? (frameId || seq),
    id: typeof raw.id === 'number' ? raw.id : seq,
    sequence: seq || undefined,
    persisted: typeof raw.persisted === 'boolean' ? raw.persisted : undefined,
    cursor: typeof raw.cursor === 'number' ? raw.cursor : null,
    event_type: eventType,
    event_family: eventFamily,
    project_id: typeof raw.project_id === 'number' ? raw.project_id : 0,
    task_id: typeof raw.task_id === 'number' ? raw.task_id : null,
    session_id: typeof raw.session_id === 'number' ? raw.session_id : null,
    turn_id: typeof raw.turn_id === 'number' ? raw.turn_id : null,
    worker_id: typeof raw.worker_id === 'number' ? raw.worker_id : null,
    worker_run_id: typeof raw.worker_run_id === 'number' ? raw.worker_run_id : null,
    attempt_id: typeof raw.attempt_id === 'string' ? raw.attempt_id : null,
    attempt_no: typeof raw.attempt_no === 'number' ? raw.attempt_no : null,
    plan_version: typeof raw.plan_version === 'number' ? raw.plan_version : null,
    job_id: typeof raw.job_id === 'number' ? raw.job_id : null,
    job_event_id: typeof raw.job_event_id === 'number' ? raw.job_event_id : null,
    correlation_id: typeof raw.correlation_id === 'string' ? raw.correlation_id : '',
    trace_id: typeof raw.trace_id === 'string' ? raw.trace_id : '',
    timestamp: typeof raw.timestamp === 'string' ? raw.timestamp : null,
    payload,
  };
}

/** 按单调 sequence/event_id 去重并升序排列任务事件，同时更新最大游标。 */
export function dedupSortTaskEvents(
  incoming: SuperAgentEventEnvelope[],
  seenIds: Set<number>,
  currentCursor: number,
): { fresh: SuperAgentEventEnvelope[]; nextCursor: number } {
  const fresh: SuperAgentEventEnvelope[] = [];
  let nextCursor = currentCursor;
  for (const ev of incoming) {
    const eid = extractNumericCursor(ev);
    if (!eid || seenIds.has(eid)) continue;
    seenIds.add(eid);
    fresh.push({ ...ev, event_id: eid, id: eid, sequence: eid });
    if (eid > nextCursor) nextCursor = eid;
  }
  fresh.sort((a, b) => a.id - b.id);
  return { fresh, nextCursor };
}

export interface EventsPageParam {
  before_id?: number;
  before_turn_id?: number;
  eventsExhausted?: boolean;
  turnsExhausted?: boolean;
}

export const INITIAL_EVENTS_PAGE_PARAM: EventsPageParam = {
  before_id: 2_147_483_647,
  before_turn_id: undefined,
  eventsExhausted: false,
  turnsExhausted: false,
};

/** 计算事件历史与轮次投影的下一页参数：双游标独立推进，耗尽一方传 undefined 且标记已耗尽。 */
export function resolveNextEventsPageParam(
  page: { next_cursor?: number | null; next_turn_cursor?: number | null },
  lastParam?: EventsPageParam,
): EventsPageParam | undefined {
  const nextBeforeId = !lastParam?.eventsExhausted && typeof page.next_cursor === 'number' && page.next_cursor > 0
    ? page.next_cursor
    : undefined;
  const nextBeforeTurnId = !lastParam?.turnsExhausted && typeof page.next_turn_cursor === 'number' && page.next_turn_cursor > 0
    ? page.next_turn_cursor
    : undefined;
  const eventsExhausted = nextBeforeId === undefined;
  const turnsExhausted = nextBeforeTurnId === undefined;
  if (eventsExhausted && turnsExhausted) return undefined;
  return {
    before_id: nextBeforeId,
    before_turn_id: nextBeforeTurnId,
    eventsExhausted,
    turnsExhausted,
  };
}

/** 从 stream.reconnect 轮转帧中提取服务端建议的持久化游标 after_id。 */
export function extractReconnectAfterId(
  envelope: Pick<SuperAgentEventEnvelope, 'payload'>,
  raw?: Record<string, unknown>,
): number {
  const candidate = envelope.payload?.after_id ?? raw?.after_id;
  return typeof candidate === 'number' && Number.isFinite(candidate) && candidate > 0
    ? Math.floor(candidate)
    : 0;
}

export interface ActivityHistoryPageLike {
  items: SuperAgentEventEnvelope[];
  turns?: Array<{ turn_id: number; assistant_message_id?: number | null }>;
}

/** 将会话级持久化活动事件按轮次关联到对应助手消息 ID，按持久化 event_id 去重并保序。 */
export function buildHistoricalActivitiesByMessage(
  history?: ActivityHistoryPageLike | null,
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

/** 将由新到旧拉取的多页历史按时间升序合并后投影为消息级活动列表。 */
export function projectActivityPages(source?: ActivityHistoryPageLike[]): Record<number, LiveActivityItem[]> {
  const pages = source?.slice().reverse();
  if (!pages?.length) return {};
  return buildHistoricalActivitiesByMessage({
    turns: pages.flatMap((p) => p.turns ?? []),
    items: pages.flatMap((p) => p.items),
  });
}
