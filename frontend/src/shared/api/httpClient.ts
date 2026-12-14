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

export class AuthExpiredError extends Error {
  readonly code = 'AUTH_EXPIRED';
  readonly isAuthExpired = true;

  constructor(message = '登录状态已失效，请重新登录') {
    super(message);
    this.name = 'AuthExpiredError';
  }
}

let onUnauthorizedHandler: (() => void) | null = null;
let refreshTokenPromise: Promise<string | null> | null = null;

export function registerUnauthorizedHandler(handler: () => void): void {
  onUnauthorizedHandler = handler;
}

function redirectToLoginWithReturnPath(): void {
  if (typeof window === 'undefined') return;
  const { pathname, search, hash } = window.location;
  if (pathname.startsWith('/login')) return;
  const current = `${pathname}${search}${hash}`;
  const target = `/login?redirect=${encodeURIComponent(current)}`;
  window.location.assign(target);
}

/** 全局单例 Token 刷新：并发 401 复用同一刷新 Promise，避免重复刷新风暴。 */
async function refreshAccessTokenSingleFlight(): Promise<string | null> {
  if (refreshTokenPromise) return refreshTokenPromise;
  const currentToken = tokenStore.get();
  refreshTokenPromise = (async () => {
    try {
      const resp = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        credentials: 'include',
        headers: {
          Accept: 'application/json',
          ...(currentToken ? { Authorization: `Bearer ${currentToken}` } : {}),
        },
      });
      if (!resp.ok) return null;
      const data = (await resp.json().catch(() => null)) as { access_token?: string } | null;
      if (data?.access_token && typeof data.access_token === 'string') {
        tokenStore.set(data.access_token);
        return data.access_token;
      }
      return null;
    } catch {
      return null;
    } finally {
      refreshTokenPromise = null;
    }
  })();
  return refreshTokenPromise;
}

/**
 * 统一带鉴权与 401 自动续期的原生 fetch 封装（供所有 SSE 流式请求复用）：
 * - 自动注入最新 Bearer Token；
 * - 遇到 HTTP 401 时复用全局单例 Refresh Token Promise 刷新并重试一次；
 * - 刷新失败时清理本地凭证、通知全局鉴权回调、携带当前路径跳转 /login，并抛出不可重试的 AuthExpiredError。
 */
export async function authorizedFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const buildInit = (token: string | null): RequestInit => {
    const headers = new Headers(init.headers ?? {});
    if (token) headers.set('Authorization', `Bearer ${token}`);
    else headers.delete('Authorization');
    return { ...init, headers };
  };

  let response = await fetch(input, buildInit(tokenStore.get()));
  if (response.status !== 401) return response;

  const refreshed = await refreshAccessTokenSingleFlight();
  if (refreshed) {
    response = await fetch(input, buildInit(refreshed));
    if (response.status !== 401) return response;
  }

  tokenStore.clear();
  onUnauthorizedHandler?.();
  redirectToLoginWithReturnPath();
  throw new AuthExpiredError();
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
  const response = await authorizedFetch(`/api/v1${path}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(body),
    signal,
  });

  return readEventStream(response, onEvent);
}

export async function readEventStream(response: Response, onEvent: (packet: SseEventPacket) => void) {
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
