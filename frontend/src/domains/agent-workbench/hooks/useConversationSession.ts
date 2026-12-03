/**
 * SuperAgent 三入口共享会话生命周期 Hook：
 * - 不可变请求归属令牌隔离并发/切换会话回调，防止过期 finally 污染新请求；
 * - 复用 useConversationHistory 提供最新页默认加载与游标分页归并；
 * - 按项目 + 入口 + 会话保留可恢复草稿，仅在服务端确认持久化后清空；
 * - 生成并跨重试复用 client_message_id，支持断线恢复查询。
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  conversationApi,
  ConversationStreamError,
  streamConversationMessage,
  type ConversationSendPayload,
  type ConversationStreamDone,
} from '../api/conversationApi';
import {
  createRequestToken,
  generateClientMessageId,
  isCurrentRequestToken,
  readStoredDraft,
  readStoredSessionId,
  writeStoredDraft,
  writeStoredSessionId,
  type RequestOwnershipToken,
} from '../api/conversationStateHelpers';
import { useConversationHistory } from './useConversationHistory';
import { getErrorMessage } from '@/shared/api/httpClient';

export type ConversationTurnPhase = 'idle' | 'accepted' | 'running' | 'reconnecting' | 'failed';

interface UseConversationSessionOptions {
  projectId: number;
  scopeKey: 'home' | 'workbench' | 'panel';
  initialSessionId?: number | null;
  onTaskCreated?: (taskId: number) => void;
  onAfterSend?: (result: ConversationStreamDone) => void | Promise<void>;
}

export function useConversationSession({
  projectId, scopeKey, initialSessionId = null, onTaskCreated, onAfterSend,
}: UseConversationSessionOptions) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [searchText, setSearchText] = useState('');
  const [includeArchived, setIncludeArchived] = useState(false);
  const [activeSessionId, setActiveSessionIdState] = useState<number | null>(
    () => initialSessionId ?? readStoredSessionId(projectId, scopeKey),
  );
  const [draft, setDraftState] = useState(() => readStoredDraft(projectId, scopeKey, initialSessionId ?? readStoredSessionId(projectId, scopeKey)));
  const [streaming, setStreaming] = useState(false);
  const [turnPhase, setTurnPhase] = useState<ConversationTurnPhase>('idle');
  const [streamDraft, setStreamDraft] = useState('');
  const [pendingUserText, setPendingUserText] = useState('');
  const [lastError, setLastError] = useState<{ code: string; message: string } | null>(null);

  const activeRequestRef = useRef<RequestOwnershipToken | null>(null);
  const lastPayloadRef = useRef<ConversationSendPayload | null>(null);
  const unmountedRef = useRef(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      activeRequestRef.current?.controller.abort();
      activeRequestRef.current = null;
    };
  }, []);

  const resetTransient = useCallback((nextSessionId: number | null) => {
    activeRequestRef.current?.controller.abort();
    activeRequestRef.current = null;
    lastPayloadRef.current = null;
    setStreaming(false);
    setTurnPhase('idle');
    setStreamDraft('');
    setPendingUserText('');
    setLastError(null);
    setDraftState(readStoredDraft(projectId, scopeKey, nextSessionId));
  }, [projectId, scopeKey]);

  useEffect(() => {
    const targetId = initialSessionId ?? readStoredSessionId(projectId, scopeKey);
    resetTransient(targetId);
    setActiveSessionIdState(targetId);
  }, [projectId, scopeKey, initialSessionId, resetTransient]);

  const setActiveSessionId = useCallback((id: number | null) => {
    resetTransient(id);
    setActiveSessionIdState(id);
    writeStoredSessionId(projectId, scopeKey, id);
  }, [projectId, scopeKey, resetTransient]);

  const clearInvalidSession = useCallback(() => setActiveSessionId(null), [setActiveSessionId]);
  const setDraft = useCallback((next: string) => {
    setDraftState(next);
    writeStoredDraft(projectId, scopeKey, activeSessionId, next);
  }, [activeSessionId, projectId, scopeKey]);

  const conversationsQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversations', searchText, includeArchived],
    queryFn: () => conversationApi.list(projectId, { q: searchText.trim() || undefined, include_archived: includeArchived, limit: 60 }),
  });
  const history = useConversationHistory(projectId, activeSessionId, clearInvalidSession);

  const invalidateAll = useCallback(async (sid?: number | null) => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversations'] }),
      sid ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', sid] }) : Promise.resolve(),
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks'] }),
    ]);
  }, [projectId, queryClient]);

  const sendMessage = useCallback(async (payload: ConversationSendPayload): Promise<ConversationStreamDone | null> => {
    const trimmed = payload.message.trim();
    if (!trimmed || activeRequestRef.current) return null;
    const requestPayload: ConversationSendPayload = { ...payload, message: trimmed, client_message_id: payload.client_message_id || generateClientMessageId() };
    const token = createRequestToken(projectId, activeSessionId);
    activeRequestRef.current = token;
    lastPayloadRef.current = requestPayload;
    setStreaming(true); setTurnPhase('accepted'); setStreamDraft(''); setPendingUserText(trimmed); setLastError(null);
    const isOwned = () => !unmountedRef.current && isCurrentRequestToken(activeRequestRef.current, token);
    let sid = token.sessionId;
    try {
      if (!sid) {
        const created = await conversationApi.create(projectId, {
          title: trimmed.slice(0, 60), page_context: payload.page_context ?? undefined, pinned_context: payload.page_context ?? undefined,
        });
        if (!isOwned()) return null;
        sid = created.id;
        setActiveSessionIdState(sid); writeStoredSessionId(projectId, scopeKey, sid); writeStoredDraft(projectId, scopeKey, null, '');
      }
      const result = await streamConversationMessage(
        projectId, sid, requestPayload,
        {
          onAccepted: () => { if (!isOwned()) return; setTurnPhase('running'); setDraftState(''); writeStoredDraft(projectId, scopeKey, sid, ''); },
          onToken: (text) => { if (isOwned()) { setTurnPhase('running'); setStreamDraft(text); } },
          onTaskCreated: (info) => { if (isOwned()) onTaskCreated?.(info.task_id); },
        },
        token.controller.signal,
      );
      if (!isOwned()) return null;
      setDraftState(''); writeStoredDraft(projectId, scopeKey, sid, ''); lastPayloadRef.current = null; setTurnPhase('idle');
      await invalidateAll(sid);
      if (isOwned()) await onAfterSend?.(result);
      return result;
    } catch (cause) {
      if (!isOwned()) return null;
      const code = cause instanceof ConversationStreamError ? cause.code : 'SEND_FAILED';
      const msg = cause instanceof ConversationStreamError ? cause.message : getErrorMessage(cause);
      if (code === 'STREAM_INTERRUPTED' && sid && requestPayload.client_message_id) {
        setTurnPhase('reconnecting');
        const snap = await conversationApi.getTurnStatus(projectId, sid, requestPayload.client_message_id).catch(() => null);
        if (isOwned() && snap?.phase === 'completed' && snap.result) {
          setDraftState(''); writeStoredDraft(projectId, scopeKey, sid, ''); lastPayloadRef.current = null; setTurnPhase('idle');
          await invalidateAll(sid);
          if (isOwned()) await onAfterSend?.(snap.result);
          return snap.result;
        }
      }
      setTurnPhase(code === 'STREAM_INTERRUPTED' ? 'reconnecting' : 'failed');
      setLastError({ code, message: msg });
      return null;
    } finally {
      if (!unmountedRef.current && activeRequestRef.current?.requestId === token.requestId) {
        activeRequestRef.current = null; setStreaming(false); setStreamDraft(''); setPendingUserText('');
      }
    }
  }, [activeSessionId, invalidateAll, onAfterSend, onTaskCreated, projectId, scopeKey]);

  const cancelReply = useCallback(() => {
    const current = activeRequestRef.current;
    if (!current) return;
    activeRequestRef.current = null; current.controller.abort();
    setStreaming(false); setTurnPhase('idle'); setStreamDraft(''); setPendingUserText('');
    message.info('已停止当前回复（后台运行中的任务不受影响）');
  }, [message]);

  const updateMeta = useCallback(async (sessionId: number, patch: Parameters<typeof conversationApi.update>[2], toast?: string, archiveHide?: boolean) => {
    const updated = await conversationApi.update(projectId, sessionId, patch);
    if (archiveHide && activeSessionId === sessionId && !includeArchived) setActiveSessionId(null);
    await invalidateAll(sessionId);
    if (toast) message.success(toast);
    return updated;
  }, [activeSessionId, includeArchived, invalidateAll, message, projectId, setActiveSessionId]);

  return {
    activeSessionId, setActiveSessionId, searchText, setSearchText, includeArchived, setIncludeArchived,
    draft, setDraft, conversations: conversationsQuery.data ?? [], conversationsLoading: conversationsQuery.isPending,
    conversationsError: conversationsQuery.error, refetchConversations: conversationsQuery.refetch,
    ...history, streaming, turnPhase, streamDraft, pendingUserText, lastError,
    clearError: () => setLastError(null), hasActiveChatModel: history.detail?.has_active_chat_model ?? true,
    sendMessage, cancelReply,
    retryLastMessage: () => (lastPayloadRef.current ? sendMessage(lastPayloadRef.current) : Promise.resolve(null)),
    renameConversation: (sid: number, title: string, rev?: number) => updateMeta(sid, { title, expected_revision: rev }, '对话已重命名'),
    toggleArchiveConversation: (sid: number, archived: boolean, rev?: number) => updateMeta(sid, { status: archived ? 'archived' : 'active', expected_revision: rev }, archived ? '对话已归档' : '对话已恢复', archived),
    updatePinnedContext: (sid: number, pinned: Record<string, unknown>, rev?: number) => updateMeta(sid, { pinned_context: pinned, expected_revision: rev }),
  };
}
