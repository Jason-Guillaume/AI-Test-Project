/**
 * SuperAgent 会话状态纯函数工具：
 * - 按稳定消息 ID 去重归并历史分页与实时新消息（杜绝覆盖与乱序）；
 * - 按项目 + 入口作用域 + 会话 ID 持久化可恢复草稿；
 * - 严格区分 403/404 权限/不存在错误与瞬时网络/5xx 故障；
 * - 生成不可变请求归属令牌与幂等 client_message_id。
 */
import type { ConversationMessage } from './conversationApi';

export interface RequestOwnershipToken {
  readonly requestId: string;
  readonly projectId: number;
  readonly sessionId: number | null;
  readonly controller: AbortController;
}

const sessionKey = (scope: string, projectId: number) => `atp_sa_conv:${scope}:${projectId}`;
const draftKey = (scope: string, projectId: number, sessionId: number | null) =>
  `atp_sa_draft:${scope}:${projectId}:${sessionId ?? 'new'}`;

export function readStoredSessionId(projectId: number, scopeKey: string): number | null {
  try {
    const parsed = Number.parseInt(sessionStorage.getItem(sessionKey(scopeKey, projectId)) ?? '', 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

export function writeStoredSessionId(projectId: number, scopeKey: string, id: number | null): void {
  try {
    const key = sessionKey(scopeKey, projectId);
    if (id) sessionStorage.setItem(key, String(id));
    else sessionStorage.removeItem(key);
  } catch {
    // 忽略浏览器受限存储异常
  }
}

export function readStoredDraft(projectId: number, scopeKey: string, sessionId: number | null): string {
  try {
    return sessionStorage.getItem(draftKey(scopeKey, projectId, sessionId)) ?? '';
  } catch {
    return '';
  }
}

export function writeStoredDraft(projectId: number, scopeKey: string, sessionId: number | null, text: string): void {
  try {
    const key = draftKey(scopeKey, projectId, sessionId);
    if (text) sessionStorage.setItem(key, text);
    else sessionStorage.removeItem(key);
  } catch {
    // 忽略浏览器受限存储异常
  }
}

export function mergeMessagesById(
  existing: ConversationMessage[],
  incoming: ConversationMessage[],
): ConversationMessage[] {
  const byId = new Map<number, ConversationMessage>();
  for (const item of existing) byId.set(item.id, item);
  for (const item of incoming) byId.set(item.id, item);
  return Array.from(byId.values()).sort((a, b) => a.id - b.id);
}

export function extractHttpStatus(error: unknown): number | null {
  if (!error || typeof error !== 'object') return null;
  const candidate = error as { status?: unknown; response?: { status?: unknown } };
  if (typeof candidate.response?.status === 'number') return candidate.response.status;
  if (typeof candidate.status === 'number') return candidate.status;
  return null;
}

export function isNotFoundOrForbiddenError(error: unknown): boolean {
  const status = extractHttpStatus(error);
  return status === 403 || status === 404;
}

export function generateClientMessageId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `cm-${crypto.randomUUID()}`;
  }
  return `cm-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function createRequestToken(projectId: number, sessionId: number | null): RequestOwnershipToken {
  return {
    requestId: generateClientMessageId(),
    projectId,
    sessionId,
    controller: new AbortController(),
  };
}

export function isCurrentRequestToken(
  active: RequestOwnershipToken | null,
  token: RequestOwnershipToken,
): boolean {
  return Boolean(active && active.requestId === token.requestId && !token.controller.signal.aborted);
}
