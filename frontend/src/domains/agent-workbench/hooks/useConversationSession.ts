/**
 * SuperAgent 三入口共享会话生命周期 Hook：
 * 按 projectId + scope 隔离本地会话记忆，支持流式回复、停止回复（不取消后台任务）、失败保留草稿与重试。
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
import { getErrorMessage } from '@/shared/api/httpClient';

interface UseConversationSessionOptions {
  projectId: number;
  scopeKey: 'home' | 'workbench' | 'panel';
  initialSessionId?: number | null;
  onTaskCreated?: (taskId: number) => void;
  onAfterSend?: (result: ConversationStreamDone) => void | Promise<void>;
}

const storageKey = (scope: string, projectId: number) => `atp_sa_conv:${scope}:${projectId}`;

function readStoredId(projectId: number, scopeKey: string): number | null {
  try {
    const parsed = Number.parseInt(sessionStorage.getItem(storageKey(scopeKey, projectId)) ?? '', 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
  } catch {
    return null;
  }
}

function writeStoredId(projectId: number, scopeKey: string, id: number | null) {
  try {
    const k = storageKey(scopeKey, projectId);
    if (id) sessionStorage.setItem(k, String(id));
    else sessionStorage.removeItem(k);
  } catch {
    // 忽略浏览器受限存储异常
  }
}

export function useConversationSession({
  projectId, scopeKey, initialSessionId = null, onTaskCreated, onAfterSend,
}: UseConversationSessionOptions) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [searchText, setSearchText] = useState('');
  const [includeArchived, setIncludeArchived] = useState(false);
  const [activeSessionId, setActiveSessionIdState] = useState<number | null>(
    () => initialSessionId ?? readStoredId(projectId, scopeKey),
  );
  const [streaming, setStreaming] = useState(false);
  const [streamDraft, setStreamDraft] = useState('');
  const [pendingUserText, setPendingUserText] = useState('');
  const [lastError, setLastError] = useState<{ code: string; message: string } | null>(null);
  const lastPayloadRef = useRef<ConversationSendPayload | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setStreamDraft('');
    setPendingUserText('');
    setLastError(null);
    setActiveSessionIdState(initialSessionId ?? readStoredId(projectId, scopeKey));
  }, [projectId, scopeKey, initialSessionId]);

  const setActiveSessionId = useCallback((id: number | null) => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setStreamDraft('');
    setPendingUserText('');
    setLastError(null);
    setActiveSessionIdState(id);
    writeStoredId(projectId, scopeKey, id);
  }, [projectId, scopeKey]);

  const conversationsQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversations', searchText, includeArchived],
    queryFn: () => conversationApi.list(projectId, { q: searchText.trim() || undefined, include_archived: includeArchived, limit: 60 }),
  });

  const detailQuery = useQuery({
    queryKey: ['superagent', projectId, 'conversation-detail', activeSessionId],
    queryFn: () => conversationApi.get(projectId, activeSessionId!),
    enabled: Boolean(activeSessionId),
    retry: false,
  });

  useEffect(() => {
    if (detailQuery.isError && activeSessionId) setActiveSessionId(null);
  }, [detailQuery.isError, activeSessionId, setActiveSessionId]);

  const invalidateAll = useCallback(async (sid?: number | null) => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversations'] }),
      sid ? queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'conversation-detail', sid] }) : Promise.resolve(),
      queryClient.invalidateQueries({ queryKey: ['superagent', projectId, 'tasks'] }),
    ]);
  }, [projectId, queryClient]);

  const createNewConversation = useCallback(async (opts?: {
    title?: string; page_context?: Record<string, unknown> | null; pinned_context?: Record<string, unknown> | null;
  }) => {
    const created = await conversationApi.create(projectId, opts);
    setActiveSessionId(created.id);
    await invalidateAll(created.id);
    return created;
  }, [projectId, setActiveSessionId, invalidateAll]);

  const sendMessage = useCallback(async (payload: ConversationSendPayload): Promise<ConversationStreamDone | null> => {
    const trimmed = payload.message.trim();
    if (!trimmed || abortRef.current) return null;
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    lastPayloadRef.current = { ...payload, message: trimmed };
    setStreaming(true);
    setStreamDraft('');
    setPendingUserText(trimmed);
    setLastError(null);
    try {
      let sid = activeSessionId;
      if (!sid) {
        const created = await conversationApi.create(projectId, {
          title: trimmed.slice(0, 60),
          page_context: payload.page_context ?? undefined,
          pinned_context: payload.page_context ?? undefined,
        });
        sid = created.id;
        setActiveSessionIdState(sid);
        writeStoredId(projectId, scopeKey, sid);
      }
      const result = await streamConversationMessage(
        projectId, sid, { ...payload, message: trimmed },
        { onToken: setStreamDraft, onTaskCreated: (info) => onTaskCreated?.(info.task_id) },
        ctrl.signal,
      );
      await invalidateAll(sid);
      await onAfterSend?.(result);
      return result;
    } catch (cause) {
      if (ctrl.signal.aborted) {
        message.info('已停止当前回复（后台运行中的任务不受影响）');
        return null;
      }
      const code = cause instanceof ConversationStreamError ? cause.code : 'SEND_FAILED';
      const msg = cause instanceof ConversationStreamError ? cause.message : getErrorMessage(cause);
      setLastError({ code, message: msg });
      return null;
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setStreamDraft('');
      setPendingUserText('');
    }
  }, [activeSessionId, invalidateAll, message, onAfterSend, onTaskCreated, projectId, scopeKey]);

  const renameConversation = useCallback(async (sessionId: number, title: string, expectedRevision?: number) => {
    const updated = await conversationApi.update(projectId, sessionId, { title, expected_revision: expectedRevision });
    await invalidateAll(sessionId);
    message.success('对话已重命名');
    return updated;
  }, [invalidateAll, message, projectId]);

  const toggleArchiveConversation = useCallback(async (sessionId: number, archived: boolean, expectedRevision?: number) => {
    const updated = await conversationApi.update(projectId, sessionId, {
      status: archived ? 'archived' : 'active', expected_revision: expectedRevision,
    });
    if (archived && activeSessionId === sessionId && !includeArchived) setActiveSessionId(null);
    await invalidateAll(sessionId);
    message.success(archived ? '对话已归档' : '对话已恢复');
    return updated;
  }, [activeSessionId, includeArchived, invalidateAll, message, projectId, setActiveSessionId]);

  const updatePinnedContext = useCallback(async (sessionId: number, pinned: Record<string, unknown>, expectedRevision?: number) => {
    const updated = await conversationApi.update(projectId, sessionId, { pinned_context: pinned, expected_revision: expectedRevision });
    await invalidateAll(sessionId);
    return updated;
  }, [invalidateAll, projectId]);

  return {
    activeSessionId, setActiveSessionId, searchText, setSearchText, includeArchived, setIncludeArchived,
    conversations: conversationsQuery.data ?? [], conversationsLoading: conversationsQuery.isPending,
    conversationsError: conversationsQuery.error, refetchConversations: conversationsQuery.refetch,
    detail: detailQuery.data, detailLoading: detailQuery.isPending && Boolean(activeSessionId),
    refetchDetail: detailQuery.refetch, streaming, streamDraft, pendingUserText, lastError,
    clearError: () => setLastError(null), hasActiveChatModel: detailQuery.data?.has_active_chat_model ?? true,
    createNewConversation, sendMessage, cancelReply: () => abortRef.current?.abort(),
    retryLastMessage: () => (lastPayloadRef.current ? sendMessage(lastPayloadRef.current) : Promise.resolve(null)),
    renameConversation, toggleArchiveConversation, updatePinnedContext,
  };
}
