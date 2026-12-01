/**
 * 统一 HTTP 客户端与 SSE 流式请求封装。
 * 负责自动注入 Bearer Token、统一错误解包、401 登录过期回调处理以及流式 SSE 解析。
 */
import axios, { AxiosError } from 'axios';

export interface ApiErrorEnvelope {
  code?: string;
  message?: string;
  detail?: string;
  request_id?: string;
}

const TOKEN_STORAGE_KEY = 'atp_v2_access_token';

export const tokenStore = {
  get: (): string | null => localStorage.getItem(TOKEN_STORAGE_KEY),
  set: (token: string): void => localStorage.setItem(TOKEN_STORAGE_KEY, token),
  clear: (): void => localStorage.removeItem(TOKEN_STORAGE_KEY),
};

let onUnauthorizedHandler: (() => void) | null = null;

export function registerUnauthorizedHandler(handler: () => void): void {
  onUnauthorizedHandler = handler;
}

export const httpClient = axios.create({
  baseURL: '/api/v1',
  timeout: 20_000,
});

httpClient.interceptors.request.use((config) => {
  const token = tokenStore.get();
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

httpClient.interceptors.response.use(
  (response) => response,
  (error: AxiosError<ApiErrorEnvelope>) => {
    if (error.response?.status === 401 && !error.config?.url?.includes('/auth/login')) {
      tokenStore.clear();
      onUnauthorizedHandler?.();
    }
    return Promise.reject(error);
  },
);

export function getErrorMessage(error: unknown, fallback = '请求失败，请稍后重试'): string {
  if (axios.isAxiosError<ApiErrorEnvelope>(error)) {
    const data = error.response?.data;
    if (typeof data?.message === 'string' && data.message.trim()) {
      return data.message;
    }
    if (typeof data?.detail === 'string' && data.detail.trim()) {
      return data.detail;
    }
    if (error.message) {
      return error.message;
    }
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

export interface SseEventPacket {
  event: string;
  data: string;
}

/**
 * 发起带 Bearer 鉴权的 POST SSE 流式请求，按事件逐帧回调给调用方。
 */
export async function streamSsePost(
  path: string,
  body: Record<string, unknown>,
  onEvent: (packet: SseEventPacket) => void,
  signal?: AbortSignal,
): Promise<void> {
  const token = tokenStore.get();
  const response = await fetch(`/api/v1${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });

  if (response.status === 401) {
    tokenStore.clear();
    onUnauthorizedHandler?.();
    throw new Error('登录状态已失效，请重新登录');
  }
  if (!response.ok || !response.body) {
    const text = await response.text().catch(() => '');
    throw new Error(text || `流式请求失败（HTTP ${response.status}）`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split(/\r?\n\r?\n/);
      buffer = chunks.pop() ?? '';
      for (const chunk of chunks) {
        const lines = chunk.split(/\r?\n/);
        let eventName = 'message';
        const dataLines: string[] = [];
        for (const line of lines) {
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trim());
          }
        }
        if (dataLines.length > 0) {
          onEvent({ event: eventName, data: dataLines.join('\n') });
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
