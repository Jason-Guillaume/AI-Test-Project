/**
 * SuperAgent GET SSE 流式读取器与 sessionStorage 游标工具。
 */
import { tokenStore } from '@/shared/api/httpClient';
import type { SuperAgentEventEnvelope } from './superagentTypes';

export interface SseReadCallbacks {
  onOpen?: () => void;
  onEvent: (envelope: SuperAgentEventEnvelope) => void;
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
    sessionStorage.setItem(cursorStorageKey(projectId, taskId), String(cursor));
  } catch {
    // 忽略浏览器受限存储模式下的写入异常
  }
}

/**
 * 发起带 Bearer Token 与 Last-Event-ID 的 GET SSE 订阅，返回是否收到服务端 done 正常闭合。
 */
export async function consumeTaskEventSse(
  projectId: number,
  taskId: number,
  afterId: number,
  callbacks: SseReadCallbacks,
  signal: AbortSignal,
): Promise<boolean> {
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
  const reader = resp.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let closedByDone = false;

  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? '';

      for (const frame of frames) {
        let eventName = 'message';
        const dataLines: string[] = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith(':')) continue;
          if (line.startsWith('event:')) eventName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (!dataLines.length) continue;
        const rawData = dataLines.join('\n');
        if (eventName === 'done') {
          closedByDone = true;
          callbacks.onDone();
        } else if (eventName === 'error') {
          callbacks.onErrorEvent?.(rawData);
        } else {
          try {
            callbacks.onEvent(JSON.parse(rawData) as SuperAgentEventEnvelope);
          } catch {
            // 忽略非标准 JSON 帧
          }
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
  return closedByDone;
}
