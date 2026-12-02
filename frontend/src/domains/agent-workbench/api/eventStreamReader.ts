/**
 * SuperAgent GET SSE 流式读取器与 sessionStorage 游标工具。
 */
import { tokenStore } from '@/shared/api/httpClient';
import type { SuperAgentEventEnvelope, TaskChatResponse } from './superagentTypes';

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
  let closedByDone = false;
  for await (const frame of readFrames(resp.body, signal)) {
    if (frame.name === 'done') {
      closedByDone = true;
      callbacks.onDone();
    } else if (frame.name === 'error') {
      callbacks.onErrorEvent?.(frame.data);
    } else {
      try {
        callbacks.onEvent(JSON.parse(frame.data) as SuperAgentEventEnvelope);
      } catch {
        // 忽略非标准 JSON 帧。
      }
    }
  }
  return closedByDone;
}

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
      Accept: 'text/event-stream', 'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) throw new Error(`模型对话连接失败（HTTP ${response.status}）`);
  for await (const frame of readFrames(response.body, signal)) {
    const item = JSON.parse(frame.data);
    if (frame.name === 'delta' && typeof item.text === 'string') onDraft(item.text);
    if (frame.name === 'error') throw new Error(item.message || '模型对话失败');
    if (frame.name === 'completed') return item as TaskChatResponse;
  }
  throw new Error('模型对话连接中断，请重试');
}

async function* readFrames(body: ReadableStream<Uint8Array>, signal: AbortSignal) {
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? '';
      for (const frame of frames) {
        let name = 'message';
        const dataLines: string[] = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith('event:')) name = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
        }
        if (dataLines.length) yield { name, data: dataLines.join('\n') };
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
